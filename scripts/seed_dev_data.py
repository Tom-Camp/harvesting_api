"""Seed a local development database with realistic sample data.

Usage (migrations must already be applied)::

    docker compose up -d db
    uv run alembic upgrade head
    uv run python -m scripts.seed_dev_data [--reset]

The script refuses to run unless all of these hold (read from ``.env`` / the environment):

- ``ENVIRONMENT=development``
- ``POSTGRES_HOST`` is local (localhost, 127.0.0.1, ::1 or db)
- ``POSTGRES_DB`` ends in ``_dev``

Re-running it is safe: every record is looked up by a natural key (email, garden owner + name,
plant species + variety, ...) before being created. Existing seed users get their dev password,
role and status re-applied, and expired or used seed invitations are reopened. ``--reset``
deletes only the data owned by the seed users before seeding again.

This file is excluded from the production Docker image (see ``.dockerignore``).
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, col, select

import app.models  # noqa: F401  (registers every table on SQLModel.metadata)
from app.auth.passwords import hash_password, verify_password
from app.models.garden import Garden, GardenNote
from app.models.garden_member import GardenInvitation, GardenMember, GardenMemberRole
from app.models.password_reset import PasswordResetToken
from app.models.plant import CareInfo, Harvest, Note, NoteLabel, Plant, PlantType, UnitType
from app.models.site_invitation import SiteInvitation
from app.models.user import User, UserRole, UserStatus
from app.schemas.garden import GardenCreate
from app.schemas.user import UserCreate
from app.services.garden import create_garden
from app.services.garden_member import create_invitation
from app.services.site_invitation import create_site_invitation
from app.services.user import create_user

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "db"})
DEV_DB_SUFFIX = "_dev"
INVITATION_TTL = timedelta(days=7)


class SeedError(RuntimeError):
    pass


# Dev-only credentials. Never reuse these anywhere real.
DEV_PASSWORD = "seed-Garden-Dev-2026!"  # noqa: S105


# --------------------------------------------------------------------------------------------
# Seed definitions
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SeedUser:
    email: str
    username: str
    first_name: str
    last_name: str
    status: UserStatus
    role: UserRole = UserRole.USER


@dataclass(frozen=True)
class SeedCare:
    """Canned CareInfo text, so seeding never calls the Anthropic API."""

    planting: str
    care: str
    harvesting: str
    summary: str
    latin_name: str


@dataclass(frozen=True)
class SeedPlant:
    plant_type: PlantType
    species: str
    variety: str | None = None
    latin_name: str | None = None
    plot: str | None = None
    planted_days_ago: int | None = None
    archived_days_ago: int | None = None
    harvest_unit: UnitType | None = None
    notes: tuple[tuple[NoteLabel, str], ...] = ()
    harvests: tuple[tuple[int, UnitType], ...] = ()
    care: SeedCare | None = None


@dataclass(frozen=True)
class SeedGarden:
    owner_email: str
    name: str
    location: str
    description: str | None = None
    members: tuple[str, ...] = ()
    notes: tuple[tuple[NoteLabel, str], ...] = ()
    plants: tuple[SeedPlant, ...] = ()


ADMIN = SeedUser("admin@example.com", "admin", "Ada", "Admin", UserStatus.ACTIVE, UserRole.ADMIN)
ALICE = SeedUser("alice@example.com", "alice", "Alice", "Green", UserStatus.ACTIVE)
BOB = SeedUser("bob@example.com", "bob", "Bob", "Furrow", UserStatus.ACTIVE)
CAROL = SeedUser("carol@example.com", "carol", "Carol", "Sprout", UserStatus.ACTIVE)
PENDING = SeedUser("pending@example.com", "pending", "Pat", "Pending", UserStatus.PENDING)

SEED_USERS: tuple[SeedUser, ...] = (ADMIN, ALICE, BOB, CAROL, PENDING)

SITE_INVITE_EMAIL = "invitee@example.com"
GARDEN_INVITE_EMAIL = "garden-invitee@example.com"

TOMATO_CARE = SeedCare(
    planting="Transplant after the last frost into full sun, 24-36 inches apart, burying the stem deeply.",
    care="Water deeply 1-2 times a week, mulch to keep soil moisture even, and stake or cage early.",
    harvesting="Pick when fruits are fully coloured and give slightly to a gentle squeeze.",
    summary="A heavy feeder that rewards consistent watering with a long summer harvest.",
    latin_name="Solanum lycopersicum",
)
BASIL_CARE = SeedCare(
    planting="Sow or transplant once nights stay above 50°F, in rich, well-drained soil.",
    care="Pinch the growing tips regularly and remove flower buds to keep leaves coming.",
    harvesting="Harvest the top sets of leaves often; never strip more than a third of the plant.",
    summary="A fast-growing warm-season herb that thrives on frequent picking.",
    latin_name="Ocimum basilicum",
)
BLUEBERRY_CARE = SeedCare(
    planting="Plant in acidic soil (pH 4.5-5.5) amended with peat or pine bark, in full sun.",
    care="Keep evenly moist, mulch with pine needles, and prune old canes in late winter.",
    harvesting="Berries are ripe a few days after turning fully blue; they should roll off easily.",
    summary="A long-lived shrub that needs acidic soil but needs little else once established.",
    latin_name="Vaccinium corymbosum",
)

SEED_GARDENS: tuple[SeedGarden, ...] = (
    SeedGarden(
        owner_email=ALICE.email,
        name="Alice's Backyard",
        location="Austin, TX",
        description="Raised beds and a herb spiral, shared with Bob.",
        members=(BOB.email,),
        notes=(
            (NoteLabel.MILESTONE, "Finished building the third raised bed."),
            (NoteLabel.ACTION, "Order more mulch before the summer heat."),
            (NoteLabel.PEST, "Fire ants near the compost bin."),
        ),
        plants=(
            SeedPlant(
                PlantType.VEGETABLE,
                "tomato",
                variety="Cherokee Purple",
                latin_name="Solanum lycopersicum",
                plot="Bed 1",
                planted_days_ago=75,
                harvest_unit=UnitType.POUND,
                notes=(
                    (NoteLabel.MILESTONE, "First flowers opened."),
                    (NoteLabel.PEST, "Spotted a hornworm; removed by hand."),
                    (NoteLabel.HARVEST, "First ripe tomato of the season!"),
                ),
                harvests=((2, UnitType.POUND), (3, UnitType.POUND)),
                care=TOMATO_CARE,
            ),
            SeedPlant(
                PlantType.HERB,
                "basil",
                variety="Genovese",
                plot="Herb spiral",
                planted_days_ago=40,
                harvest_unit=UnitType.BUNCHES,
                notes=((NoteLabel.ACTION, "Pinched back flower buds."),),
                harvests=((4, UnitType.BUNCHES),),
                care=BASIL_CARE,
            ),
            SeedPlant(
                PlantType.VEGETABLE,
                "zucchini",
                variety="Black Beauty",
                plot="Bed 2",
                planted_days_ago=60,
                harvest_unit=UnitType.ITEMS,
                harvests=((6, UnitType.ITEMS), (4, UnitType.ITEMS)),
            ),
            SeedPlant(
                PlantType.VEGETABLE,
                "pea",
                variety="Sugar Snap",
                plot="Bed 3",
                planted_days_ago=150,
                archived_days_ago=30,
                harvest_unit=UnitType.GRAM,
                notes=((NoteLabel.NOTE, "Done for the season; pulled the vines."),),
                harvests=((800, UnitType.GRAM),),
            ),
        ),
    ),
    SeedGarden(
        owner_email=BOB.email,
        name="Bob's Allotment",
        location="Portland, OR",
        description="A community allotment plot with berries and flowers.",
        notes=((NoteLabel.NOTE, "Plot fees paid for the year."),),
        plants=(
            SeedPlant(
                PlantType.SHRUB,
                "blueberry",
                variety="Bluecrop",
                latin_name="Vaccinium corymbosum",
                plot="North fence",
                planted_days_ago=400,
                harvest_unit=UnitType.KILOGRAM,
                harvests=((1, UnitType.KILOGRAM),),
                care=BLUEBERRY_CARE,
            ),
            SeedPlant(
                PlantType.FLOWER,
                "dahlia",
                variety="Café au Lait",
                plot="Cut-flower row",
                planted_days_ago=90,
                notes=((NoteLabel.MILESTONE, "First bloom - huge!"),),
            ),
            SeedPlant(PlantType.VINE, "grape", variety="Concord", plot="Arbor"),
        ),
    ),
    SeedGarden(
        owner_email=CAROL.email,
        name="Carol's Balcony",
        location="Chicago, IL",
        plants=(
            SeedPlant(
                PlantType.FRUIT,
                "strawberry",
                variety="Albion",
                plot="Hanging basket",
                planted_days_ago=50,
                harvest_unit=UnitType.OUNCE,
                harvests=((12, UnitType.OUNCE),),
            ),
            SeedPlant(
                PlantType.HERB,
                "mint",
                plot="Window box",
                harvest_unit=UnitType.JARS,
                harvests=((2, UnitType.JARS),),
            ),
            SeedPlant(PlantType.TREE, "lemon", variety="Meyer", latin_name="Citrus × meyeri"),  # noqa: RUF001
        ),
    ),
)


@dataclass
class SeedSummary:
    created: dict[str, int] = field(default_factory=dict)

    def add(self, kind: str, n: int = 1) -> None:
        self.created[kind] = self.created.get(kind, 0) + n


# --------------------------------------------------------------------------------------------
# Seeding
# --------------------------------------------------------------------------------------------


async def _get_or_create_user(session: AsyncSession, spec: SeedUser, summary: SeedSummary) -> User:
    result = await session.execute(select(User).where(User.email == spec.email))
    user: User | None = result.scalar_one_or_none()
    if user is not None:
        # Re-apply the seed's login, role and status so the printed summary stays true.
        password_ok = user.password_hash is not None and verify_password(DEV_PASSWORD, user.password_hash)
        if password_ok and user.role == spec.role and user.status == spec.status:
            return user
        if not password_ok:
            user.password_hash = hash_password(DEV_PASSWORD)
        user.role = spec.role
        user.status = spec.status
        session.add(user)
        await session.commit()
        summary.add("users_restored")
        return user

    result = await session.execute(select(User).where(User.username == spec.username))
    taken: User | None = result.scalar_one_or_none()
    if taken is not None:
        raise SeedError(
            f"Username {spec.username!r} is already used by {taken.email}. Rename or delete that "
            f"account before seeding (seed user {spec.email} needs this username)."
        )
    user = await create_user(
        session,
        UserCreate(
            email=spec.email,
            password=DEV_PASSWORD,
            username=spec.username,
            first_name=spec.first_name,
            last_name=spec.last_name,
        ),
        initial_status=spec.status,
    )
    # create_user may bootstrap an ADMIN_EMAIL match; pin the seed's intended role/status.
    user.status = spec.status
    user.role = spec.role
    session.add(user)
    await session.commit()
    summary.add("users")
    return user


async def _seed_plant(session: AsyncSession, garden_id: UUID, spec: SeedPlant, summary: SeedSummary) -> None:
    result = await session.execute(
        select(Plant).where(
            Plant.garden_id == garden_id,
            Plant.species == spec.species,
            Plant.variety == spec.variety if spec.variety is not None else col(Plant.variety).is_(None),
        )
    )
    if result.scalar_one_or_none() is not None:
        return

    now = datetime.now(UTC)
    plant = Plant(
        garden_id=garden_id,
        plant_type=spec.plant_type,
        species=spec.species,
        variety=spec.variety,
        latin_name=spec.latin_name,
        plot=spec.plot,
        harvest_unit=spec.harvest_unit,
        planted_date=now - timedelta(days=spec.planted_days_ago)
        if spec.planted_days_ago is not None
        else None,
        archived_at=now - timedelta(days=spec.archived_days_ago)
        if spec.archived_days_ago is not None
        else None,
    )
    session.add(plant)
    await session.flush()
    summary.add("plants")

    for label, text in spec.notes:
        session.add(Note(plant_id=plant.id, label=label, note=text))
        summary.add("notes")
    for amount, unit in spec.harvests:
        session.add(Harvest(plant_id=plant.id, amount=amount, unit=unit))
        summary.add("harvests")
    if spec.care is not None:
        c = spec.care
        session.add(
            CareInfo(
                plant_id=plant.id,
                planting=c.planting,
                care=c.care,
                harvesting=c.harvesting,
                summary=c.summary,
                latin_name=c.latin_name,
            )
        )
        summary.add("care_info")
    await session.commit()


async def _seed_garden(
    session: AsyncSession, spec: SeedGarden, users: dict[str, User], summary: SeedSummary
) -> Garden:
    owner = users[spec.owner_email]
    result = await session.execute(
        select(Garden).where(Garden.user_id == owner.id, Garden.name == spec.name)
    )
    garden = result.scalar_one_or_none()
    if garden is None:
        # create_garden generates the slug and adds the OWNER membership.
        garden = await create_garden(
            session,
            owner.id,
            GardenCreate(name=spec.name, location=spec.location, description=spec.description),
        )
        summary.add("gardens")
        summary.add("garden_members")
        for label, text in spec.notes:
            session.add(GardenNote(garden_id=garden.id, label=label, note=text))
            summary.add("garden_notes")
        await session.commit()

    for email in spec.members:
        member = users[email]
        result = await session.execute(
            select(GardenMember).where(
                GardenMember.garden_id == garden.id, GardenMember.user_id == member.id
            )
        )
        if result.scalar_one_or_none() is None:
            session.add(GardenMember(garden_id=garden.id, user_id=member.id, role=GardenMemberRole.MEMBER))
            await session.commit()
            summary.add("garden_members")

    for plant_spec in spec.plants:
        await _seed_plant(session, garden.id, plant_spec, summary)
    return garden


def _invitation_needs_refresh(expires_at: datetime, accepted_at: datetime | None, now: datetime) -> bool:
    if expires_at.tzinfo is None:  # SQLite drops tzinfo
        expires_at = expires_at.replace(tzinfo=UTC)
    return accepted_at is not None or expires_at <= now


async def _seed_invitations(
    session: AsyncSession, users: dict[str, User], gardens: list[Garden], summary: SeedSummary
) -> None:
    now = datetime.now(UTC)
    admin = users[ADMIN.email]
    result = await session.execute(
        select(SiteInvitation)
        .where(SiteInvitation.invited_email == SITE_INVITE_EMAIL)
        .order_by(col(SiteInvitation.created_at).desc())
    )
    site_invite: SiteInvitation | None = result.scalars().first()
    if site_invite is None:
        await create_site_invitation(session, SITE_INVITE_EMAIL, admin.id)
        summary.add("site_invitations")
    elif _invitation_needs_refresh(site_invite.expires_at, site_invite.accepted_at, now):
        site_invite.expires_at = now + INVITATION_TTL
        site_invite.accepted_at = None
        session.add(site_invite)
        await session.commit()
        summary.add("invitations_reopened")

    garden = gardens[0]
    result = await session.execute(
        select(GardenInvitation)
        .where(
            GardenInvitation.garden_id == garden.id, GardenInvitation.invited_email == GARDEN_INVITE_EMAIL
        )
        .order_by(col(GardenInvitation.created_at).desc())
    )
    garden_invite: GardenInvitation | None = result.scalars().first()
    if garden_invite is None:
        await create_invitation(session, garden.id, garden.user_id, GARDEN_INVITE_EMAIL)
        summary.add("garden_invitations")
    elif _invitation_needs_refresh(garden_invite.expires_at, garden_invite.accepted_at, now):
        garden_invite.expires_at = now + INVITATION_TTL
        garden_invite.accepted_at = None
        session.add(garden_invite)
        await session.commit()
        summary.add("invitations_reopened")


async def seed(session: AsyncSession) -> SeedSummary:
    """Create the sample data, skipping anything that already exists.

    Raises SeedError if a seed username is taken by a different account.
    """
    summary = SeedSummary()
    users = {spec.email: await _get_or_create_user(session, spec, summary) for spec in SEED_USERS}
    gardens = [await _seed_garden(session, spec, users, summary) for spec in SEED_GARDENS]
    await _seed_invitations(session, users, gardens, summary)
    return summary


async def reset(session: AsyncSession) -> None:
    """Delete the seed users and everything they own. Other data is left alone."""
    emails = [spec.email for spec in SEED_USERS]
    user_ids = select(User.id).where(col(User.email).in_(emails))
    garden_ids = select(Garden.id).where(col(Garden.user_id).in_(user_ids))
    plant_ids = select(Plant.id).where(col(Plant.garden_id).in_(garden_ids))

    for model in (Note, Harvest, CareInfo):
        await session.execute(delete(model).where(col(model.plant_id).in_(plant_ids)))
    await session.execute(delete(Plant).where(col(Plant.garden_id).in_(garden_ids)))
    for garden_model in (GardenNote, GardenMember, GardenInvitation):
        await session.execute(delete(garden_model).where(col(garden_model.garden_id).in_(garden_ids)))
    await session.execute(delete(GardenMember).where(col(GardenMember.user_id).in_(user_ids)))
    await session.execute(
        delete(GardenInvitation).where(col(GardenInvitation.invited_by_user_id).in_(user_ids))
    )
    await session.execute(delete(SiteInvitation).where(col(SiteInvitation.invited_by_user_id).in_(user_ids)))
    await session.execute(delete(PasswordResetToken).where(col(PasswordResetToken.user_id).in_(user_ids)))
    await session.execute(delete(Garden).where(col(Garden.user_id).in_(user_ids)))
    await session.execute(delete(User).where(col(User.email).in_(emails)))
    await session.commit()


# --------------------------------------------------------------------------------------------
# Safety checks + CLI
# --------------------------------------------------------------------------------------------


def check_safe_to_run(*, environment: str, db_host: str, db_name: str) -> None:
    """Raise SeedError unless the settings clearly describe a local development database.

    A local host alone is not enough: production runs Postgres on the same server as the API,
    so its POSTGRES_HOST can be 127.0.0.1 too. The database name must also be a dev one.
    """
    if environment.lower() != "development":
        raise SeedError(f"Refusing to seed: ENVIRONMENT is {environment!r}, not 'development'.")
    if db_host.lower() not in LOCAL_HOSTS:
        raise SeedError(
            f"Refusing to seed: POSTGRES_HOST={db_host!r} does not look local "
            f"(expected one of {', '.join(sorted(LOCAL_HOSTS))})."
        )
    if not db_name.lower().endswith(DEV_DB_SUFFIX):
        raise SeedError(f"Refusing to seed: POSTGRES_DB={db_name!r} does not end in {DEV_DB_SUFFIX!r}.")


async def check_tables_exist(engine: AsyncEngine) -> None:
    """Raise SeedError if any model table is missing (i.e. migrations have not run)."""
    async with engine.connect() as conn:
        existing = await conn.run_sync(lambda sync_conn: set(inspect(sync_conn).get_table_names()))
    missing = sorted(set(SQLModel.metadata.tables) - existing)
    if missing:
        raise SeedError(
            f"Missing tables: {', '.join(missing)}. Run `uv run alembic upgrade head` before seeding."
        )


def _print_summary(summary: SeedSummary) -> None:
    if summary.created:
        print("Changes:")
        for kind, n in sorted(summary.created.items()):
            print(f"  {kind:<20} {n}")
    else:
        print("Nothing to do: seed data already present and up to date.")
    print(f"\nDev logins (password for all: {DEV_PASSWORD}):")
    for spec in SEED_USERS:
        print(f"  {spec.email:<22} {spec.role.value:<6} {spec.status.value}")


async def _main(reset_first: bool) -> None:
    from app.utils.config import settings

    engine = create_async_engine(settings.database_url)
    try:
        await check_tables_exist(engine)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as session:
            if reset_first:
                await reset(session)
                print("Removed existing seed data.")
            summary = await seed(session)
    finally:
        await engine.dispose()
    _print_summary(summary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--reset", action="store_true", help="delete existing seed data before seeding")
    args = parser.parse_args(argv)

    from app.utils.config import settings

    try:
        check_safe_to_run(
            environment=settings.environment,
            db_host=settings.postgres_host,
            db_name=settings.postgres_db,
        )
        asyncio.run(_main(args.reset))
    except SeedError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (SQLAlchemyError, OSError) as exc:
        print(f"Seeding failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        print("Is Postgres running (`docker compose up -d db`) and is .env correct?", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
