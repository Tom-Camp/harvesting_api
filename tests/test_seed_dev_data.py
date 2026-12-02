from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, select

from app.auth.passwords import hash_password, verify_password
from app.models.garden import Garden, GardenNote
from app.models.garden_member import GardenInvitation, GardenMember, GardenMemberRole
from app.models.plant import CareInfo, Harvest, Note, Plant, PlantType
from app.models.site_invitation import SiteInvitation
from app.models.user import User, UserRole, UserStatus
from app.utils.config import Settings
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
    ("environment", "host", "db_name"),
    [
        ("production", "localhost", "harvest_food_dev"),
        ("", "localhost", "harvest_food_dev"),
        ("development", "db.example.com", "harvest_food_dev"),
        ("development", "10.0.0.5", "harvest_food_dev"),
        # Production Postgres can be on 127.0.0.1 too; the DB name must still be a dev one.
        ("development", "127.0.0.1", "harvest_food"),
        ("development", "localhost", "harvest_dev_backup"),
    ],
)
def test_check_safe_to_run_refuses(environment: str, host: str, db_name: str):
    with pytest.raises(SeedError, match="Refusing to seed"):
        check_safe_to_run(environment=environment, db_host=host, db_name=db_name)


@pytest.mark.parametrize(
    ("environment", "host", "db_name"),
    [
        ("development", "localhost", "harvest_food_dev"),
        ("Development", "127.0.0.1", "HARVEST_DEV"),
        ("development", "db", "x_dev"),
    ],
)
def test_check_safe_to_run_allows(environment: str, host: str, db_name: str):
    check_safe_to_run(environment=environment, db_host=host, db_name=db_name)


def test_settings_environment_defaults_to_production():
    assert Settings.model_fields["environment"].default == "production"


async def test_seed_refuses_when_username_taken(session: AsyncSession):
    session.add(User(email="someone@example.com", username="alice", status=UserStatus.ACTIVE))
    await session.commit()

    with pytest.raises(SeedError, match=r"'alice' is already used by someone@example\.com"):
        await seed(session)


async def test_seed_restores_existing_seed_users(session: AsyncSession):
    await seed(session)
    pending = (await session.execute(select(User).where(User.email == "pending@example.com"))).scalar_one()
    pending.status = UserStatus.ACTIVE
    pending.password_hash = hash_password("something-else-entirely-9!")
    await session.commit()

    summary = await seed(session)

    assert summary.created == {"users_restored": 1}
    await session.refresh(pending)
    assert pending.status == UserStatus.PENDING
    assert pending.password_hash is not None
    assert verify_password(DEV_PASSWORD, pending.password_hash)


async def test_seed_reopens_expired_and_accepted_invitations(session: AsyncSession):
    await seed(session)
    site_invite = (await session.execute(select(SiteInvitation))).scalar_one()
    garden_invite = (await session.execute(select(GardenInvitation))).scalar_one()
    site_invite.expires_at = datetime.now(UTC) - timedelta(days=3)
    garden_invite.accepted_at = datetime.now(UTC)
    await session.commit()

    summary = await seed(session)

    assert summary.created == {"invitations_reopened": 2}
    assert (await _counts(session))[SiteInvitation] == 1
    await session.refresh(site_invite)
    await session.refresh(garden_invite)
    assert site_invite.expires_at.replace(tzinfo=UTC) > datetime.now(UTC)
    assert garden_invite.accepted_at is None


async def test_zero_days_ago_sets_dates(session: AsyncSession, test_garden: Garden):
    from scripts.seed_dev_data import SeedPlant, SeedSummary, _seed_plant

    spec = SeedPlant(PlantType.HERB, "chive", planted_days_ago=0, archived_days_ago=0)
    await _seed_plant(session, test_garden.id, spec, SeedSummary())

    plant = (await session.execute(select(Plant).where(Plant.species == "chive"))).scalar_one()
    assert plant.planted_date is not None
    assert plant.archived_at is not None
