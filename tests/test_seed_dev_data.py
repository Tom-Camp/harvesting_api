import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, select

from app.auth.passwords import verify_password
from app.models.garden import Garden, GardenNote
from app.models.garden_member import GardenInvitation, GardenMember, GardenMemberRole
from app.models.plant import CareInfo, Harvest, Note, Plant
from app.models.site_invitation import SiteInvitation
from app.models.user import User, UserRole, UserStatus
from scripts.seed_dev_data import (
    DEV_PASSWORD,
    SeedError,
    check_safe_to_run,
    check_tables_exist,
    reset,
    seed,
)

EXPECTED_COUNTS: dict[type[SQLModel], int] = {
    User: 5,
    Garden: 3,
    GardenMember: 4,
    GardenNote: 4,
    Plant: 10,
    Note: 6,
    Harvest: 9,
    CareInfo: 3,
    SiteInvitation: 1,
    GardenInvitation: 1,
}


async def _counts(session: AsyncSession) -> dict[type[SQLModel], int]:
    return {
        model: (await session.execute(select(func.count()).select_from(model))).scalar_one()
        for model in EXPECTED_COUNTS
    }


async def test_seed_creates_expected_rows(session: AsyncSession):
    summary = await seed(session)

    assert await _counts(session) == EXPECTED_COUNTS
    assert summary.created["users"] == 5


async def test_seed_users_roles_and_passwords(session: AsyncSession):
    await seed(session)

    users = {u.email: u for u in (await session.execute(select(User))).scalars()}
    assert users["admin@example.com"].role == UserRole.ADMIN
    assert users["admin@example.com"].status == UserStatus.ACTIVE
    assert users["pending@example.com"].status == UserStatus.PENDING
    assert sum(u.status == UserStatus.ACTIVE and u.role == UserRole.USER for u in users.values()) == 3
    for user in users.values():
        assert user.password_hash is not None
        assert verify_password(DEV_PASSWORD, user.password_hash)


async def test_seed_shared_garden_and_archived_plant(session: AsyncSession):
    await seed(session)

    roles = (await session.execute(select(GardenMember.role))).scalars().all()
    assert roles.count(GardenMemberRole.OWNER) == 3
    assert roles.count(GardenMemberRole.MEMBER) == 1
    archived = (await session.execute(select(Plant).where(Plant.archived_at.is_not(None)))).scalars().all()  # type: ignore[union-attr]
    assert len(archived) == 1
    slugs = (await session.execute(select(Garden.slug))).scalars().all()
    assert all(slugs) and len(set(slugs)) == len(slugs)


async def test_seed_is_idempotent(session: AsyncSession):
    await seed(session)
    summary = await seed(session)

    assert summary.created == {}
    assert await _counts(session) == EXPECTED_COUNTS


async def test_reset_removes_seed_data_only(session: AsyncSession, test_user: User, test_plant: Plant):
    await seed(session)
    await reset(session)

    counts = await _counts(session)
    assert counts[User] == 1  # the non-seed fixture user survives
    assert counts[Garden] == 1
    assert counts[Plant] == 1
    assert counts[SiteInvitation] == 0

    await seed(session)
    assert (await _counts(session))[User] == 6


async def test_check_tables_exist_passes_after_create_all(engine):
    await check_tables_exist(engine)


async def test_check_tables_exist_fails_without_migrations():
    from sqlalchemy.ext.asyncio import create_async_engine

    empty = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        with pytest.raises(SeedError, match="alembic upgrade head"):
            await check_tables_exist(empty)
    finally:
        await empty.dispose()


@pytest.mark.parametrize(
    ("dev_flag", "environment", "host"),
    [
        (False, None, "localhost"),
        (False, "production", "localhost"),
        (True, None, "db.example.com"),
        (False, "development", "10.0.0.5"),
    ],
)
def test_check_safe_to_run_refuses(dev_flag: bool, environment: str | None, host: str):
    with pytest.raises(SeedError):
        check_safe_to_run(dev_flag=dev_flag, environment=environment, db_host=host)


@pytest.mark.parametrize(
    ("dev_flag", "environment", "host"),
    [(True, None, "localhost"), (False, "development", "127.0.0.1"), (False, "Development", "db")],
)
def test_check_safe_to_run_allows(dev_flag: bool, environment: str | None, host: str):
    check_safe_to_run(dev_flag=dev_flag, environment=environment, db_host=host)
