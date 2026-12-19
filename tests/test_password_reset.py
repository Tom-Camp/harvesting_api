import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import asyncpg
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import SQLModel, select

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
