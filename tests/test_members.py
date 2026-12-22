import logging
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.garden import Garden
from app.models.garden_member import GardenInvitation, GardenMember, GardenMemberRole
from app.models.user import User
from app.services import garden_member as member_service
from app.utils.config import settings


async def test_list_members(client: AsyncClient, test_garden: Garden):
    response = await client.get(f"/api/v1/gardens/{test_garden.slug}/members")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["role"] == "owner"


async def test_list_members_not_a_member(second_client: AsyncClient, test_garden: Garden):
    response = await second_client.get(f"/api/v1/gardens/{test_garden.slug}/members")
    assert response.status_code == 403


async def test_invite_member(client: AsyncClient, session: AsyncSession, test_garden: Garden):
    with patch("app.api.v1.members.send_invitation_email", new=AsyncMock()) as mock_send:
        response = await client.post(
            f"/api/v1/gardens/{test_garden.slug}/members/invite",
            json={"email": "newuser@example.com"},
        )
    assert response.status_code == 201
    data = response.json()
    assert data["invited_email"] == "newuser@example.com"
    assert "token" not in data
    mock_send.assert_awaited_once()
    to_email, invite_url, _garden_name, _inviter_name = mock_send.call_args.args
    assert to_email == "newuser@example.com"
    invitation = (await session.execute(select(GardenInvitation))).scalar_one()
    assert invite_url == f"{settings.app_base_url}/invitations/{invitation.token}"


@pytest.mark.parametrize("email", ["not-an-email", "", "a@example.com\r\nBcc: b@example.com"])
async def test_invite_member_invalid_email(
    client: AsyncClient, session: AsyncSession, test_garden: Garden, email: str
):
    with patch("app.api.v1.members.send_invitation_email", new=AsyncMock()) as mock_send:
        response = await client.post(
            f"/api/v1/gardens/{test_garden.slug}/members/invite",
            json={"email": email},
        )
    assert response.status_code == 422
    mock_send.assert_not_awaited()
    assert (await session.execute(select(GardenInvitation))).scalar_one_or_none() is None


async def test_invite_member_non_owner_forbidden(
    session: AsyncSession, second_user: User, test_garden: Garden, second_client: AsyncClient
):
    session.add(GardenMember(garden_id=test_garden.id, user_id=second_user.id, role=GardenMemberRole.MEMBER))
    await session.commit()

    response = await second_client.post(
        f"/api/v1/gardens/{test_garden.slug}/members/invite",
        json={"email": "someone@example.com"},
    )
    assert response.status_code == 403


async def test_remove_member(
    session: AsyncSession, second_user: User, test_garden: Garden, client: AsyncClient
):
    session.add(GardenMember(garden_id=test_garden.id, user_id=second_user.id, role=GardenMemberRole.MEMBER))
    await session.commit()

    response = await client.delete(f"/api/v1/gardens/{test_garden.slug}/members/{second_user.id}")
    assert response.status_code == 204


async def test_remove_member_not_found(client: AsyncClient, test_garden: Garden):
    response = await client.delete(f"/api/v1/gardens/{test_garden.slug}/members/{uuid.uuid4()}")
    assert response.status_code == 404


async def test_cannot_remove_owner(client: AsyncClient, test_garden: Garden, test_user: User):
    response = await client.delete(f"/api/v1/gardens/{test_garden.slug}/members/{test_user.id}")
    assert response.status_code == 400


async def test_non_owner_cannot_remove_member(
    session: AsyncSession,
    second_user: User,
    test_garden: Garden,
    test_user: User,
    second_client: AsyncClient,
):
    session.add(GardenMember(garden_id=test_garden.id, user_id=second_user.id, role=GardenMemberRole.MEMBER))
    await session.commit()

    response = await second_client.delete(f"/api/v1/gardens/{test_garden.slug}/members/{test_user.id}")
    assert response.status_code == 403


async def test_accept_invitation(
    session: AsyncSession,
    test_garden: Garden,
    test_user: User,
    second_user: User,
    second_client: AsyncClient,
):
    invitation = await member_service.create_invitation(
        session,
        garden_id=test_garden.id,
        invited_by_user_id=test_user.id,
        email=second_user.email,
    )
    response = await second_client.post(f"/api/v1/invitations/{invitation.token}/accept")
    assert response.status_code == 201
    assert response.json()["role"] == "member"


async def test_accept_invitation_not_found(second_client: AsyncClient):
    response = await second_client.post("/api/v1/invitations/nonexistent-token/accept")
    assert response.status_code == 404


async def _invite(session: AsyncSession, garden: Garden, email: str) -> GardenInvitation:
    return await member_service.create_invitation(
        session, garden_id=garden.id, invited_by_user_id=garden.user_id, email=email
    )


async def _memberships(session: AsyncSession, garden: Garden, user: User) -> list[GardenMember]:
    result = await session.execute(
        select(GardenMember).where(GardenMember.garden_id == garden.id, GardenMember.user_id == user.id)
    )
    return list(result.scalars().all())


async def test_accept_invitation_after_login_auto_accept(
    session: AsyncSession, test_garden: Garden, second_user: User, second_client: AsyncClient
):
    invitation = await _invite(session, test_garden, second_user.email)
    await member_service.accept_pending_invitations(session, second_user)  # what login does
    accepted_at = invitation.accepted_at
    assert accepted_at is not None
    [existing] = await _memberships(session, test_garden, second_user)

    response = await second_client.post(f"/api/v1/invitations/{invitation.token}/accept")

    assert response.status_code == 201
    assert response.json()["id"] == str(existing.id)
    assert len(await _memberships(session, test_garden, second_user)) == 1
    await session.refresh(invitation)
    assert invitation.accepted_at is not None
    assert invitation.accepted_at.replace(tzinfo=None) == accepted_at.replace(tzinfo=None)


async def test_accept_pending_invitation_as_existing_member(
    session: AsyncSession, test_garden: Garden, second_user: User, member_client: AsyncClient
):
    invitation = await _invite(session, test_garden, second_user.email)

    response = await member_client.post(f"/api/v1/invitations/{invitation.token}/accept")

    assert response.status_code == 201
    assert response.json()["role"] == "member"
    assert len(await _memberships(session, test_garden, second_user)) == 1
    await session.refresh(invitation)
    assert invitation.accepted_at is not None


async def test_accept_invitation_as_owner_keeps_owner_role(
    session: AsyncSession, test_garden: Garden, test_user: User, client: AsyncClient
):
    invitation = await _invite(session, test_garden, test_user.email)

    response = await client.post(f"/api/v1/invitations/{invitation.token}/accept")

    assert response.status_code == 201
    assert response.json()["role"] == "owner"
    [membership] = await _memberships(session, test_garden, test_user)
    assert membership.role == GardenMemberRole.OWNER


async def test_accept_used_invitation_after_removal_from_garden(
    session: AsyncSession, test_garden: Garden, second_user: User, second_client: AsyncClient
):
    invitation = await _invite(session, test_garden, second_user.email)
    await member_service.accept_pending_invitations(session, second_user)
    [membership] = await _memberships(session, test_garden, second_user)
    await member_service.remove_member(session, membership)

    response = await second_client.post(f"/api/v1/invitations/{invitation.token}/accept")

    assert response.status_code == 400
    assert await _memberships(session, test_garden, second_user) == []


async def test_accept_invitation_issued_to_someone_else(
    session: AsyncSession, test_garden: Garden, second_user: User, second_client: AsyncClient
):
    invitation = await _invite(session, test_garden, "someone-else@example.com")

    response = await second_client.post(f"/api/v1/invitations/{invitation.token}/accept")

    assert response.status_code == 403
    assert await _memberships(session, test_garden, second_user) == []
    await session.refresh(invitation)
    assert invitation.accepted_at is None


async def test_accept_invitation_email_is_case_insensitive(
    session: AsyncSession, test_garden: Garden, second_user: User, second_client: AsyncClient
):
    invitation = await _invite(session, test_garden, second_user.email.upper())
    response = await second_client.post(f"/api/v1/invitations/{invitation.token}/accept")
    assert response.status_code == 201


async def test_member_can_list_members(member_client: AsyncClient, test_garden: Garden):
    response = await member_client.get(f"/api/v1/gardens/{test_garden.slug}/members")
    assert response.status_code == 200
    assert len(response.json()) >= 1


async def test_unauthenticated_cannot_list_members(unauthed_client: AsyncClient, test_garden: Garden):
    response = await unauthed_client.get(f"/api/v1/gardens/{test_garden.slug}/members")
    assert response.status_code == 401


async def test_unauthenticated_cannot_invite_member(unauthed_client: AsyncClient, test_garden: Garden):
    response = await unauthed_client.post(
        f"/api/v1/gardens/{test_garden.slug}/members/invite",
        json={"email": "someone@example.com"},
    )
    assert response.status_code == 401


async def test_unauthenticated_cannot_remove_member(
    unauthed_client: AsyncClient, test_garden: Garden, test_user: User
):
    response = await unauthed_client.delete(f"/api/v1/gardens/{test_garden.slug}/members/{test_user.id}")
    assert response.status_code == 401


async def test_invite_member_email_failure_logs_invitation_id_not_email(
    client: AsyncClient,
    test_garden: Garden,
    caplog: pytest.LogCaptureFixture,
    email_error: Exception,
):
    with (
        caplog.at_level(logging.ERROR, logger="app.api.v1.members"),
        patch("app.api.v1.members.send_invitation_email", new=AsyncMock(side_effect=email_error)),
    ):
        response = await client.post(
            f"/api/v1/gardens/{test_garden.slug}/members/invite",
            json={"email": "newuser@example.com"},
        )
    assert response.status_code == 201
    assert response.json()["id"] in caplog.text
    assert "newuser@example.com" not in caplog.text
