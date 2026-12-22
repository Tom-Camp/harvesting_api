from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select
from starlette.requests import Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import rate_limit
from app.ai.garden_advisor import PlantCareOutput
from app.main import app
from app.models.garden import Garden
from app.models.password_reset import PasswordResetToken
from app.models.plant import Plant
from app.models.user import User, UserStatus
from app.rate_limit import LoginBackoff, RateLimiter, client_key
from app.schemas.user import UserCreate
from app.services import user as user_service
from app.utils.config import settings

PASSWORD = "incorrect hoarse tattery pin"
EMAIL = "active@example.com"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(rate_limit, "time", fake)
    return fake


@pytest.fixture
async def active_user(session: AsyncSession) -> User:
    return await user_service.create_user(
        session, UserCreate(email=EMAIL, username="active", password=PASSWORD), UserStatus.ACTIVE
    )


async def _login(client: AsyncClient, password: str = PASSWORD, email: str = EMAIL) -> Response:
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password})


def _assert_limited(response: Response) -> None:
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1


# --- limiter ---


def test_limiter_window_slides_and_keys_are_separate(clock: Clock):
    limiter = RateLimiter("test", limit=2, window=60)
    limiter.check("a")
    clock.now += 30
    limiter.check("a")
    with pytest.raises(HTTPException) as exc:
        limiter.check("a")
    assert exc.value.status_code == 429
    assert exc.value.headers == {"Retry-After": "30"}
    limiter.check("b")

    clock.now += 30  # only the first request has left the window
    limiter.check("a")
    with pytest.raises(HTTPException):
        limiter.check("a")


def test_idle_keys_are_dropped(clock: Clock):
    limiter = RateLimiter("test", limit=2, window=60)
    backoff = LoginBackoff(free_attempts=2, base_lock=10, max_lock=20, forget_after=60)
    limiter.check("a")
    backoff.attempt("a@example.com")
    clock.now += 61
    limiter.check("b")
    backoff.attempt("b@example.com")
    assert set(limiter._hits) == {"b"}
    assert set(backoff._failures) == {"b@example.com"}


def test_backoff_doubles_up_to_the_cap_and_is_forgotten(clock: Clock):
    backoff = LoginBackoff(free_attempts=2, base_lock=10, max_lock=30, forget_after=100)
    backoff.attempt(EMAIL)
    for lock in (10, 20, 30, 30):
        backoff.attempt(EMAIL)
        with pytest.raises(HTTPException) as exc:
            backoff.attempt(EMAIL.upper())
        assert exc.value.headers == {"Retry-After": str(lock)}
        clock.now += lock

    clock.now += 101
    backoff.attempt(EMAIL)
    backoff.attempt(EMAIL)  # would be locked if the earlier failures still counted


# --- client IP ---


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
    ],
)
def test_client_key(host: str, key: str):
    assert client_key(Request({"type": "http", "client": (host, 1234)})) == key


async def _proxied_login(connecting_ip: str, forwarded_for: str) -> Response:
    """Log in through uvicorn's own proxy middleware, as it is set up in production."""
    proxied_app: Any = ProxyHeadersMiddleware(cast(Any, app))
    transport = ASGITransport(app=proxied_app, client=(connecting_ip, 1234))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(
            "/api/v1/auth/login",
            json={"email": "not-an-email", "password": "x"},
            headers={"X-Forwarded-For": forwarded_for},
        )


async def test_clients_behind_the_proxy_have_separate_limits(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rate_limit.login_limiter, "limit", 1)
    assert (await _proxied_login("127.0.0.1", "203.0.113.1")).status_code == 422
    assert (await _proxied_login("127.0.0.1", "203.0.113.2")).status_code == 422
    # The proxy appends the real address, so one the client made up comes first and is ignored.
    _assert_limited(await _proxied_login("127.0.0.1", "198.51.100.9, 203.0.113.1"))


async def test_forwarded_header_is_ignored_from_untrusted_clients(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rate_limit.login_limiter, "limit", 1)
    assert (await _proxied_login("203.0.113.1", "198.51.100.1")).status_code == 422
    _assert_limited(await _proxied_login("203.0.113.1", "198.51.100.2"))


# --- auth routes ---


async def test_login_limited_per_ip(unauthed_client: AsyncClient):
    for i in range(rate_limit.login_limiter.limit):
        assert (await _login(unauthed_client, email=f"user{i}@example.com")).status_code == 401
    _assert_limited(await _login(unauthed_client, email="another@example.com"))


@pytest.mark.parametrize("email", [EMAIL, "unknown@example.com"])
async def test_failed_logins_lock_the_account(
    unauthed_client: AsyncClient, active_user: User, email: str, clock: Clock
):
    for _ in range(rate_limit.login_backoff.free_attempts):
        assert (await _login(unauthed_client, "wrong", email)).status_code == 401
    _assert_limited(await _login(unauthed_client, PASSWORD, email))

    clock.now += rate_limit.login_backoff.base_lock
    expected = 200 if email == EMAIL else 401
    assert (await _login(unauthed_client, PASSWORD, email)).status_code == expected


async def test_successful_login_clears_failures(unauthed_client: AsyncClient, active_user: User):
    for _ in range(2):
        for _ in range(rate_limit.login_backoff.free_attempts - 1):
            assert (await _login(unauthed_client, "wrong")).status_code == 401
        assert (await _login(unauthed_client)).status_code == 200


async def test_password_reset_clears_the_lock(
    unauthed_client: AsyncClient, session: AsyncSession, active_user: User
):
    for _ in range(rate_limit.login_backoff.free_attempts):
        await _login(unauthed_client, "wrong")
    with patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock()):
        await unauthed_client.post("/api/v1/auth/forgot-password", json={"email": EMAIL})
    record = (await session.execute(select(PasswordResetToken))).scalar_one()
    new_password = "another hoarse tattery pin"
    response = await unauthed_client.post(
        "/api/v1/auth/reset-password", json={"token": record.token, "password": new_password}
    )
    assert response.status_code == 200
    assert (await _login(unauthed_client, new_password)).status_code == 200


@pytest.mark.parametrize("email", [EMAIL, "unknown@example.com"])
async def test_forgot_password_limited_per_email(
    unauthed_client: AsyncClient, active_user: User, email: str
):
    limit = rate_limit.forgot_password_email_limiter.limit
    with patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock()) as send:
        for _ in range(limit):
            response = await unauthed_client.post("/api/v1/auth/forgot-password", json={"email": email})
            assert response.status_code == 200
        _assert_limited(await unauthed_client.post("/api/v1/auth/forgot-password", json={"email": email}))
    assert send.await_count == (limit if email == EMAIL else 0)


@pytest.mark.parametrize(
    ("path", "limiter"),
    [
        ("register", rate_limit.register_limiter),
        ("forgot-password", rate_limit.forgot_password_limiter),
        ("reset-password", rate_limit.reset_password_limiter),
    ],
)
async def test_other_auth_routes_limited_per_ip(
    unauthed_client: AsyncClient, path: str, limiter: RateLimiter
):
    for _ in range(limiter.limit):
        assert (await unauthed_client.post(f"/api/v1/auth/{path}", json={})).status_code == 422
    _assert_limited(await unauthed_client.post(f"/api/v1/auth/{path}", json={}))


async def test_limits_can_be_turned_off(unauthed_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    for _ in range(rate_limit.login_limiter.limit + 1):
        assert (await _login(unauthed_client)).status_code == 401


# --- per-user routes ---


async def test_care_limited(client: AsyncClient, test_garden: Garden, test_plant: Plant):
    tips = PlantCareOutput(planting="p", care="c", harvesting="h", summary="s", latin_name="l")
    url = f"/api/v1/gardens/{test_garden.slug}/plants/{test_plant.id}/care"
    with patch("app.api.v1.plants.get_plant_tips", new=AsyncMock(return_value=tips)) as ai_call:
        for _ in range(rate_limit.care_limiter.limit):
            assert (await client.post(url)).status_code == 200
        _assert_limited(await client.post(url))
    assert ai_call.await_count == rate_limit.care_limiter.limit


async def test_feedback_limited(client: AsyncClient):
    payload = {"type": "bug", "title": "t", "description": "d"}
    issue = AsyncMock(return_value="https://github.com/test/repo/issues/1")
    with patch("app.api.v1.feedback.feedback_service.create_github_issue", new=issue):
        for _ in range(rate_limit.feedback_limiter.limit):
            assert (await client.post("/api/v1/feedback", json=payload)).status_code == 201
        _assert_limited(await client.post("/api/v1/feedback", json=payload))
    assert issue.await_count == rate_limit.feedback_limiter.limit


async def test_plant_creation_and_garden_invites_limited(client: AsyncClient, test_garden: Garden):
    for path, limiter in (
        ("plants", rate_limit.create_plant_limiter),
        ("members/invite", rate_limit.garden_invite_limiter),
    ):
        url = f"/api/v1/gardens/{test_garden.slug}/{path}"
        for _ in range(limiter.limit):
            assert (await client.post(url, json={})).status_code == 422
        _assert_limited(await client.post(url, json={}))


async def test_site_invites_limited(admin_client: AsyncClient):
    for _ in range(rate_limit.site_invite_limiter.limit):
        assert (await admin_client.post("/api/v1/admin/invitations", json={})).status_code == 422
    _assert_limited(await admin_client.post("/api/v1/admin/invitations", json={}))


async def test_user_limits_are_per_user():
    limiter = RateLimiter("test", limit=1, window=60)
    dependency = rate_limit.LimitByUser(limiter)
    await dependency(SimpleNamespace(id="a"))
    await dependency(SimpleNamespace(id="b"))
    with pytest.raises(HTTPException):
        await dependency(SimpleNamespace(id="a"))
