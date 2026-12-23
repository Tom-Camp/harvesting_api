import asyncio
import logging
from collections.abc import MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import asyncpg
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import SQLModel, select

from app.main import app
from app.models.password_reset import PasswordResetToken
from app.models.user import User, UserStatus
from app.schemas.user import UserCreate
from app.utils.config import settings


async def _active_user(session: AsyncSession, email: str = "reset@example.com") -> User:
    from app.services import user as user_service

    user = await user_service.create_user(
        session=session,
        user=UserCreate(
            email=email,
            username="active",
            password="incorrect hoarse tattery pin",
        ),
    )
    user.status = UserStatus.ACTIVE
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


# ---------------------------------------------------------------------------
# POST /auth/forgot-password
# ---------------------------------------------------------------------------


async def test_forgot_password_sends_email(unauthed_client: AsyncClient, session: AsyncSession):
    await _active_user(session)

    with patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock()) as mock_send:
        response = await unauthed_client.post(
            "/api/v1/auth/forgot-password", json={"email": "reset@example.com"}
        )

    assert response.status_code == 200
    mock_send.assert_awaited_once()
    _, reset_url = mock_send.call_args.args
    record = (await session.execute(select(PasswordResetToken))).scalar_one()
    assert reset_url == f"{settings.app_base_url}/auth/reset-password?token={record.token}"


async def test_forgot_password_ignores_email_case(unauthed_client: AsyncClient, session: AsyncSession):
    await _active_user(session)

    with patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock()) as mock_send:
        await unauthed_client.post("/api/v1/auth/forgot-password", json={"email": "Reset@Example.com"})

    mock_send.assert_awaited_once()


async def test_forgot_password_responds_before_looking_up_the_account(unauthed_client: AsyncClient):
    """The response time must not depend on whether the account exists. Calls the app directly because the test
    client only returns once background tasks have finished."""
    events: list[str] = []
    body = b'{"email": "reset@example.com"}'
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/auth/forgot-password",
        "raw_path": b"/api/v1/auth/forgot-password",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }
    requests = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive() -> dict[str, Any]:
        if requests:
            return requests.pop()
        await asyncio.Event().wait()  # the client stays connected
        raise AssertionError("unreachable")

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            events.append("response sent")

    async def lookup(*_: object) -> None:
        await asyncio.sleep(0.05)  # let anything already queued for the client go out first
        events.append("lookup")

    with patch("app.api.v1.auth.reset_service.get_user_by_email", new=lookup):
        await app(scope, receive, send)

    assert events == ["response sent", "lookup"]


async def test_forgot_password_unknown_email_still_200(unauthed_client: AsyncClient):
    """Never leak whether an email is registered."""
    with patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock()) as mock_send:
        response = await unauthed_client.post(
            "/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}
        )

    assert response.status_code == 200
    mock_send.assert_not_awaited()


async def test_forgot_password_email_failure_still_200(
    unauthed_client: AsyncClient, session: AsyncSession, email_error: Exception
):
    """A Resend API error must not surface to the caller."""
    await _active_user(session)

    with patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock(side_effect=email_error)):
        response = await unauthed_client.post(
            "/api/v1/auth/forgot-password", json={"email": "reset@example.com"}
        )

    assert response.status_code == 200


async def test_forgot_password_email_failure_logs_user_id_not_email(
    unauthed_client: AsyncClient,
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    email_error: Exception,
):
    """The failure log must not hold the address: it is personal data and reveals the account exists."""
    user = await _active_user(session)

    with (
        caplog.at_level(logging.ERROR, logger="app.api.v1.auth"),
        patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock(side_effect=email_error)),
    ):
        await unauthed_client.post("/api/v1/auth/forgot-password", json={"email": "reset@example.com"})

    assert str(user.id) in caplog.text
    assert "reset@example.com" not in caplog.text


async def test_forgot_password_database_error_matches_unknown_email(
    unauthed_client: AsyncClient,
    session: AsyncSession,
    engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
):
    """A 500 only for registered addresses would reveal which accounts exist."""
    user = await _active_user(session)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.tables[str(PasswordResetToken.__tablename__)].drop)

    with (
        caplog.at_level(logging.ERROR, logger="app.api.v1.auth"),
        patch("app.api.v1.auth.send_password_reset_email", new=AsyncMock()) as mock_send,
    ):
        registered = await unauthed_client.post(
            "/api/v1/auth/forgot-password", json={"email": "reset@example.com"}
        )
        unknown = await unauthed_client.post(
            "/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}
        )

    assert registered.status_code == unknown.status_code == 200
    assert registered.json() == unknown.json()
    mock_send.assert_not_awaited()
    assert f"Password reset token creation failed for user_id={user.id}" in caplog.text
    assert "reset@example.com" not in caplog.text


@pytest.mark.parametrize(
    ("db_error", "log_message"),
    [
        (ConnectionRefusedError("db down"), "Password reset token creation failed for user_id={}"),
        (
            asyncpg.TooManyConnectionsError("too many clients"),
            "Password reset failed for user_id={}: unexpected error",
        ),
    ],
)
async def test_forgot_password_lost_database_connection_still_200(
    unauthed_client: AsyncClient,
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    db_error: Exception,
    log_message: str,
):
    """SQLAlchemy does not wrap a failed reconnect: it raises a plain OSError or asyncpg's own error."""
    user = await _active_user(session)

    with (
        caplog.at_level(logging.ERROR, logger="app.api.v1.auth"),
        patch(
            "app.api.v1.auth.reset_service.create_reset_token",
            new=AsyncMock(side_effect=db_error),
        ),
    ):
        response = await unauthed_client.post(
            "/api/v1/auth/forgot-password", json={"email": "reset@example.com"}
        )

    assert response.status_code == 200
    assert log_message.format(user.id) in caplog.text
    assert "reset@example.com" not in caplog.text


# ---------------------------------------------------------------------------
# POST /auth/reset-password
# ---------------------------------------------------------------------------


async def test_reset_password_success(unauthed_client: AsyncClient, session: AsyncSession):
    user = await _active_user(session)

    from app.services import password_reset as reset_service

    token = await reset_service.create_reset_token(session, user)

    response = await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": token.token, "password": "NewPassword1!"},
    )
    assert response.status_code == 200

    # Login with the new password should now work
    login = await unauthed_client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": "NewPassword1!"}
    )
    assert login.status_code == 200
    assert "access_token" in login.json()


async def test_reset_password_old_password_rejected(unauthed_client: AsyncClient, session: AsyncSession):
    user = await _active_user(session)

    from app.services import password_reset as reset_service

    token = await reset_service.create_reset_token(session, user)

    await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": token.token, "password": "NewPassword1!"},
    )

    login = await unauthed_client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": "OldPassword1!"}
    )
    assert login.status_code == 401


async def test_reset_password_invalid_token(unauthed_client: AsyncClient):
    response = await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": "not-a-real-token", "password": "NewPassword1!"},
    )
    assert response.status_code == 400


async def test_reset_password_token_already_used(unauthed_client: AsyncClient, session: AsyncSession):
    user = await _active_user(session)

    from app.services import password_reset as reset_service

    token = await reset_service.create_reset_token(session, user)

    await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": token.token, "password": "NewPassword1!"},
    )
    response = await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": token.token, "password": "AnotherPassword1!"},
    )
    assert response.status_code == 400


async def test_reset_password_expired_token(unauthed_client: AsyncClient, session: AsyncSession):
    user = await _active_user(session)

    expired = PasswordResetToken(
        user_id=user.id,
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    session.add(expired)
    await session.commit()
    await session.refresh(expired)

    response = await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": expired.token, "password": "NewPassword1!"},
    )
    assert response.status_code == 400


async def test_reset_password_weak_password(unauthed_client: AsyncClient, session: AsyncSession):
    user = await _active_user(session)

    from app.services import password_reset as reset_service

    token = await reset_service.create_reset_token(session, user)

    response = await unauthed_client.post(
        "/api/v1/auth/reset-password",
        json={"token": token.token, "password": "password123"},
    )
    assert response.status_code == 422


async def test_reset_password_revokes_existing_jwts(unauthed_client: AsyncClient, session: AsyncSession):
    user = await _active_user(session)

    from app.services import password_reset as reset_service

    async def login(password: str) -> dict[str, str]:
        response = await unauthed_client.post(
            "/api/v1/auth/login", json={"email": user.email, "password": password}
        )
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    old_headers = await login("incorrect hoarse tattery pin")
    assert (await unauthed_client.get("/api/v1/users/me", headers=old_headers)).status_code == 200

    token = await reset_service.create_reset_token(session, user)
    response = await unauthed_client.post(
        "/api/v1/auth/reset-password", json={"token": token.token, "password": "NewPassword1!"}
    )
    assert response.status_code == 200

    assert (await unauthed_client.get("/api/v1/users/me", headers=old_headers)).status_code == 401
    new_headers = await login("NewPassword1!")
    assert (await unauthed_client.get("/api/v1/users/me", headers=new_headers)).status_code == 200


async def test_reset_password_invalidates_other_reset_tokens(
    unauthed_client: AsyncClient, session: AsyncSession
):
    from app.services import password_reset as reset_service

    user = await _active_user(session)
    other_user = User(email="other@example.com", status=UserStatus.ACTIVE)
    session.add(other_user)
    await session.commit()
    first = await reset_service.create_reset_token(session, user)
    second = await reset_service.create_reset_token(session, user)
    unrelated = await reset_service.create_reset_token(session, other_user)

    async def reset(token: str) -> int:
        response = await unauthed_client.post(
            "/api/v1/auth/reset-password", json={"token": token, "password": "NewPassword1!"}
        )
        return response.status_code

    assert await reset(first.token) == 200
    assert await reset(second.token) == 400
    assert await reset(unrelated.token) == 200


async def test_consume_token_rejects_token_invalidated_after_validation(
    session: AsyncSession, engine: AsyncEngine
):
    """Two resets can both validate their tokens before either consumes one; only the first may succeed."""
    from app.services import password_reset as reset_service

    user = await _active_user(session)
    first = await reset_service.create_reset_token(session, user)
    second = await reset_service.create_reset_token(session, user)

    async with AsyncSession(engine, expire_on_commit=False) as other_session:
        stale = await reset_service.get_valid_token(other_session, second.token)
        assert stale is not None
        assert await reset_service.consume_token(session, first, "NewPassword1!") is not None
        assert await reset_service.consume_token(other_session, stale, "AttackerPassword1!") is None


async def test_login_racing_a_reset_gets_a_revoked_token(
    unauthed_client: AsyncClient, session: AsyncSession
):
    """A login that checked the old password just before a reset must not get a token that outlives it."""
    from app.services import password_reset as reset_service
    from app.services import user as user_service

    user = await _active_user(session)
    token = await reset_service.create_reset_token(session, user)
    record_login = user_service.record_login

    async def reset_then_record_login(login_session: AsyncSession, login_user: User) -> User:
        await reset_service.consume_token(session, token, "NewPassword1!")
        return await record_login(login_session, login_user)

    with patch("app.api.v1.auth.user_service.record_login", new=reset_then_record_login):
        login = await unauthed_client.post(
            "/api/v1/auth/login", json={"email": user.email, "password": "incorrect hoarse tattery pin"}
        )

    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (await unauthed_client.get("/api/v1/users/me", headers=headers)).status_code == 401
