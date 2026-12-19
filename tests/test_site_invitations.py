import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.site_invitation import SiteInvitation
from app.models.user import User, UserRole, UserStatus
from app.utils.config import settings


async def test_admin_can_invite_user(admin_client: AsyncClient, session: AsyncSession):
    with patch("app.api.v1.admin.send_site_invitation_email", new=AsyncMock()) as mock_send:
        response = await admin_client.post(
            "/api/v1/admin/invitations",
            json={"email": "newuser@example.com"},
        )
    assert response.status_code == 201
    data = response.json()
    assert data["invited_email"] == "newuser@example.com"
    assert "token" not in data
    mock_send.assert_awaited_once()
    to_email, invite_url, _inviter_name = mock_send.call_args.args
    assert to_email == "newuser@example.com"
    invitation = (await session.execute(select(SiteInvitation))).scalar_one()
    assert invite_url == f"{settings.app_base_url}/auth/register?token={invitation.token}"


async def test_non_admin_cannot_invite_user(client: AsyncClient):
    response = await client.post(
        "/api/v1/admin/invitations",
        json={"email": "newuser@example.com"},
    )
    assert response.status_code == 403


async def test_admin_can_list_invitations(
    admin_client: AsyncClient, session: AsyncSession, admin_user: User
):
    session.add(
        SiteInvitation(
            invited_email="someone@example.com",
            invited_by_user_id=admin_user.id,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    await session.commit()

    response = await admin_client.get("/api/v1/admin/invitations")
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["invited_email"] == "someone@example.com"


async def test_non_admin_cannot_list_invitations(client: AsyncClient):
    response = await client.get("/api/v1/admin/invitations")
    assert response.status_code == 403


async def test_register_with_valid_invitation(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    invitation = SiteInvitation(
        invited_email="invited@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)

    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "invited@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "inviteduser",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 201
    assert "pending" not in response.json()["message"].lower()

    await session.refresh(invitation)
    assert invitation.accepted_at is not None


async def test_register_with_valid_invitation_sets_active_status(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    from sqlmodel import select

    from app.models.user import User as UserModel

    invitation = SiteInvitation(
        invited_email="active@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)

    await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "active@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "activeuser",
            "invitation_token": invitation.token,
        },
    )

    result = await session.execute(select(UserModel).where(UserModel.email == "active@example.com"))
    user = result.scalar_one()
    assert user.status == UserStatus.ACTIVE


async def _user_exists(session: AsyncSession, email: str) -> bool:
    result = await session.execute(select(User).where(User.email == email))
    return result.scalar_one_or_none() is not None


async def test_register_without_invitation_rejected(unauthed_client: AsyncClient, session: AsyncSession):
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "pending2@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "pendinguser2",
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid or expired invitation"
    assert not await _user_exists(session, "pending2@example.com")


async def test_register_with_empty_invitation_token_rejected(
    unauthed_client: AsyncClient, session: AsyncSession
):
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "empty@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "emptytoken",
            "invitation_token": "",
        },
    )
    assert response.status_code == 400
    assert not await _user_exists(session, "empty@example.com")


async def test_register_as_admin_email_without_invitation_rejected(
    unauthed_client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings, "admin_email", "boss@example.com")
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "boss@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "bossuser",
        },
    )
    assert response.status_code == 400
    assert not await _user_exists(session, "boss@example.com")


async def test_register_as_admin_email_with_invitation_gets_user_role(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings, "admin_email", "boss@example.com")
    invitation = SiteInvitation(
        invited_email="boss@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invitation)
    await session.commit()

    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "boss@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "bossuser",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 201
    result = await session.execute(select(User).where(User.email == "boss@example.com"))
    assert result.scalar_one().role == UserRole.USER


async def test_register_duplicate_username_leaves_invitation_unused(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    session.add(User(email="taken@example.com", username="takenname", status=UserStatus.ACTIVE))
    invitation = SiteInvitation(
        invited_email="fresh@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)

    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "fresh@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "takenname",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 409
    await session.refresh(invitation)
    assert invitation.accepted_at is None


async def test_register_with_invalid_token(unauthed_client: AsyncClient, session: AsyncSession):
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "user@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "someuser",
            "invitation_token": "nonexistent-token",
        },
    )
    assert response.status_code == 400
    assert not await _user_exists(session, "user@example.com")


async def test_register_with_expired_invitation(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    invitation = SiteInvitation(
        invited_email="expired@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)

    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "expired@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "expireduser",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 400
    assert not await _user_exists(session, "expired@example.com")


async def test_register_with_already_used_invitation(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    invitation = SiteInvitation(
        invited_email="used@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        accepted_at=datetime.now(UTC),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)

    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "used@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "useduser",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 400
    assert not await _user_exists(session, "used@example.com")


async def test_register_with_wrong_email_invitation(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    invitation = SiteInvitation(
        invited_email="correct@example.com",
        invited_by_user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)

    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "wrong@example.com",
            "password": "Correct-Horse-Battery-Staple1!",
            "username": "wronguser",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 400
    assert not await _user_exists(session, "wrong@example.com")


async def test_invite_user_email_failure_logs_invitation_id_not_email(
    admin_client: AsyncClient, caplog: pytest.LogCaptureFixture, email_error: Exception
):
    with (
        caplog.at_level(logging.ERROR, logger="app.api.v1.admin"),
        patch("app.api.v1.admin.send_site_invitation_email", new=AsyncMock(side_effect=email_error)),
    ):
        response = await admin_client.post(
            "/api/v1/admin/invitations", json={"email": "newuser@example.com"}
        )
    assert response.status_code == 201
    assert response.json()["id"] in caplog.text
    assert "newuser@example.com" not in caplog.text
