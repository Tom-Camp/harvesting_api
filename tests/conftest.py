import os

os.environ.setdefault("POSTGRES_USER", "test")
os.environ.setdefault("POSTGRES_PASSWORD", "test")
os.environ.setdefault("POSTGRES_DB", "test")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-at-least-32-chars-long!")
# Required by app.utils.config.Settings; without these the suite only passes where a local .env sets them.
os.environ.setdefault("GITHUB_TOKEN", "test-token")
os.environ.setdefault("GITHUB_REPO", "test/repo")
# Overrides a local .env: at DEBUG, aiosqlite logs SQL parameters, which breaks the "no email in the logs" tests.
os.environ.setdefault("LOG_LEVEL", "INFO")
os.environ["RATE_LIMIT_ENABLED"] = "true"
os.environ["DOCS_ENABLED"] = "false"  # as in production

from collections.abc import AsyncGenerator, Callable

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from app.auth.dependencies import get_current_user, require_active_user
from app.auth.tokens import create_access_token
from app.db import get_session, get_session_factory
from app.main import app
from app.models.garden import Garden
from app.models.garden_member import GardenMember, GardenMemberRole
from app.models.plant import Plant, PlantType
from app.models.user import User, UserRole, UserStatus
from app.rate_limit import reset_all

_TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture(autouse=True)
def _reset_rate_limits() -> None:
    """Limits are kept in process memory, so without this the tests would share them."""
    reset_all()


@pytest.fixture(params=["connection_error", "non_2xx_response", "malformed_api_key"])
def email_error(request: pytest.FixtureRequest) -> Exception:
    """The ways a call to the email API fails: no response, raise_for_status() on an error response, or a
    non-httpx error while building the request (httpx encodes header values as ASCII)."""
    if request.param == "malformed_api_key":
        return UnicodeEncodeError("ascii", "Bearer \u201dkey", 7, 8, "ordinal not in range(128)")
    api_request = httpx.Request("POST", "https://api.resend.com/emails")
    if request.param == "connection_error":
        return httpx.ConnectError("down", request=api_request)
    response = httpx.Response(500, request=api_request)
    return httpx.HTTPStatusError("server error", request=api_request, response=response)


@pytest_asyncio.fixture
async def engine():
    _engine = create_async_engine(
        _TEST_DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(_engine.sync_engine, "connect")
    def _enforce_foreign_keys(dbapi_connection, _record) -> None:
        # SQLite ignores foreign keys unless asked; Postgres always enforces them.
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    async with _engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield _engine
    await _engine.dispose()


@pytest_asyncio.fixture
async def session(engine) -> AsyncGenerator[AsyncSession]:
    _Session = async_sessionmaker(engine, expire_on_commit=False)
    async with _Session() as s:
        yield s


@pytest_asyncio.fixture
async def test_user(session: AsyncSession) -> User:
    user = User(
        email="testuser@example.com",
        first_name="Test",
        last_name="User",
        status=UserStatus.ACTIVE,
        role=UserRole.USER,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    session.expunge(user)
    return user


@pytest_asyncio.fixture
async def admin_user(session: AsyncSession) -> User:
    user = User(
        email="admin@example.com",
        first_name="Admin",
        status=UserStatus.ACTIVE,
        role=UserRole.ADMIN,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    session.expunge(user)
    return user


@pytest_asyncio.fixture
async def pending_user(session: AsyncSession) -> User:
    user = User(
        email="pending@example.com",
        first_name="Pending",
        status=UserStatus.PENDING,
        role=UserRole.USER,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    session.expunge(user)
    return user


@pytest_asyncio.fixture
async def second_user(session: AsyncSession) -> User:
    user = User(
        email="second@example.com",
        first_name="Second",
        status=UserStatus.ACTIVE,
        role=UserRole.USER,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    session.expunge(user)
    return user


@pytest_asyncio.fixture
async def test_garden(session: AsyncSession, test_user: User) -> Garden:
    garden = Garden(
        user_id=test_user.id, name="My Test Garden", slug="my-test-garden", location="Austin, TX"
    )
    session.add(garden)
    await session.flush()
    session.add(GardenMember(garden_id=garden.id, user_id=test_user.id, role=GardenMemberRole.OWNER))
    await session.commit()
    await session.refresh(garden)
    session.expunge(garden)
    return garden


@pytest_asyncio.fixture
async def test_plant(session: AsyncSession, test_garden: Garden) -> Plant:
    plant = Plant(
        garden_id=test_garden.id, plant_type=PlantType.VEGETABLE, species="tomato", variety="cherry"
    )
    session.add(plant)
    await session.commit()
    await session.refresh(plant)
    session.expunge(plant)
    return plant


def _session_override(engine):
    _Session = async_sessionmaker(engine, expire_on_commit=False)

    async def override():
        async with _Session() as s:
            yield s

    return override


@pytest_asyncio.fixture
async def client(engine, test_user: User) -> AsyncGenerator[AsyncClient]:
    async def override_auth():
        return test_user

    app.dependency_overrides[get_session] = _session_override(engine)
    app.dependency_overrides[get_current_user] = override_auth
    app.dependency_overrides[require_active_user] = override_auth
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def admin_client(engine, admin_user: User) -> AsyncGenerator[AsyncClient]:
    async def override_auth():
        return admin_user

    app.dependency_overrides[get_session] = _session_override(engine)
    app.dependency_overrides[get_current_user] = override_auth
    app.dependency_overrides[require_active_user] = override_auth
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def second_client(engine, second_user: User) -> AsyncGenerator[AsyncClient]:
    async def override_auth():
        return second_user

    app.dependency_overrides[get_session] = _session_override(engine)
    app.dependency_overrides[get_current_user] = override_auth
    app.dependency_overrides[require_active_user] = override_auth
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def pending_client(engine, pending_user: User) -> AsyncGenerator[AsyncClient]:
    """Client for a user whose account is pending approval — require_active_user NOT overridden."""

    async def override_get_current_user():
        return pending_user

    app.dependency_overrides[get_session] = _session_override(engine)
    app.dependency_overrides[get_current_user] = override_get_current_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def member_client(
    engine, session: AsyncSession, second_user: User, test_garden: Garden
) -> AsyncGenerator[AsyncClient]:
    """Client for second_user as an explicit MEMBER (not owner) of test_garden."""
    session.add(GardenMember(garden_id=test_garden.id, user_id=second_user.id, role=GardenMemberRole.MEMBER))
    await session.commit()

    async def override_auth():
        return second_user

    app.dependency_overrides[get_session] = _session_override(engine)
    app.dependency_overrides[get_current_user] = override_auth
    app.dependency_overrides[require_active_user] = override_auth
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def unauthed_client(engine) -> AsyncGenerator[AsyncClient]:
    app.dependency_overrides[get_session] = _session_override(engine)
    app.dependency_overrides[get_session_factory] = lambda: async_sessionmaker(
        engine, expire_on_commit=False
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def authed_client(unauthed_client: AsyncClient) -> AsyncGenerator[Callable[[User], AsyncClient]]:
    """Factory for clients that send a real JWT, so requests go through the whole auth path.

    Don't combine it with the fixtures above that override the auth dependencies: overrides apply to the whole app.
    """
    clients: list[AsyncClient] = []

    def make(user: User) -> AsyncClient:
        token = create_access_token(user.id, user.token_version)
        c = AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        )
        clients.append(c)
        return c

    yield make
    for c in clients:
        await c.aclose()
