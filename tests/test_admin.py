import uuid

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole, UserStatus
from app.services import user as user_service


async def test_list_users(admin_client: AsyncClient, test_user: User):
    response = await admin_client.get("/api/v1/admin/users")
    assert response.status_code == 200
    emails = [u["email"] for u in response.json()]
    assert test_user.email in emails


async def test_list_users_filter_by_status(admin_client: AsyncClient, pending_user: User, test_user: User):
    response = await admin_client.get("/api/v1/admin/users?status=pending")
    assert response.status_code == 200
    emails = [u["email"] for u in response.json()]
    assert pending_user.email in emails
    assert test_user.email not in emails


async def test_list_users_non_admin_forbidden(client: AsyncClient):
    response = await client.get("/api/v1/admin/users")
    assert response.status_code == 403


async def test_approve_user(admin_client: AsyncClient, pending_user: User):
    response = await admin_client.patch(f"/api/v1/admin/users/{pending_user.id}/approve")
    assert response.status_code == 200
    assert response.json()["status"] == "active"


async def test_approve_user_not_found(admin_client: AsyncClient):
    response = await admin_client.patch(f"/api/v1/admin/users/{uuid.uuid4()}/approve")
    assert response.status_code == 404


async def test_suspend_user(admin_client: AsyncClient, test_user: User):
    response = await admin_client.patch(f"/api/v1/admin/users/{test_user.id}/suspend")
    assert response.status_code == 200
    assert response.json()["status"] == "suspended"


async def test_suspend_user_not_found(admin_client: AsyncClient):
    response = await admin_client.patch(f"/api/v1/admin/users/{uuid.uuid4()}/suspend")
    assert response.status_code == 404


async def test_set_user_role(admin_client: AsyncClient, test_user: User):
    response = await admin_client.patch(
        f"/api/v1/admin/users/{test_user.id}/role",
        json={"role": "admin"},
    )
    assert response.status_code == 200
    assert response.json()["role"] == "admin"


async def test_set_user_role_not_found(admin_client: AsyncClient):
    response = await admin_client.patch(
        f"/api/v1/admin/users/{uuid.uuid4()}/role",
        json={"role": "admin"},
    )
    assert response.status_code == 404


async def test_suspend_revokes_tokens(session: AsyncSession, test_user: User):
    user = await session.get(User, test_user.id)
    assert user is not None
    assert (await user_service.suspend_user(session, user)).token_version == 1
    # Approving again must not bring the old tokens back.
    assert (await user_service.approve_user(session, user)).token_version == 1


async def test_role_change_revokes_tokens(session: AsyncSession, test_user: User):
    user = await session.get(User, test_user.id)
    assert user is not None
    assert (await user_service.set_role(session, user, UserRole.USER)).token_version == 0  # unchanged role
    assert (await user_service.set_role(session, user, UserRole.ADMIN)).token_version == 1


@pytest.mark.parametrize("role", ["unauthenticated", "owner", ""])
async def test_set_user_role_rejects_unassignable_roles(
    admin_client: AsyncClient, test_user: User, role: str
):
    response = await admin_client.patch(f"/api/v1/admin/users/{test_user.id}/role", json={"role": role})
    assert response.status_code == 422


@pytest.mark.parametrize(("action", "body"), [("role", {"role": "user"}), ("suspend", None)])
async def test_last_admin_cannot_be_demoted_or_suspended(
    admin_client: AsyncClient,
    session: AsyncSession,
    admin_user: User,
    action: str,
    body: dict[str, str] | None,
):
    # A suspended admin can't log in, so they don't count as another admin.
    session.add(User(email="gone@example.com", status=UserStatus.SUSPENDED, role=UserRole.ADMIN))
    await session.commit()

    response = await admin_client.patch(f"/api/v1/admin/users/{admin_user.id}/{action}", json=body)
    assert response.status_code == 409
    assert response.json()["detail"] == "Cannot remove the last active admin"

    user = await session.get(User, admin_user.id)
    assert user is not None
    assert (user.role, user.status, user.token_version) == (UserRole.ADMIN, UserStatus.ACTIVE, 0)


async def test_last_admin_cannot_be_deleted(session: AsyncSession, admin_user: User):
    # The route already refuses to delete your own account; this covers two admins deleting each other.
    user = await session.get(User, admin_user.id)
    assert user is not None
    with pytest.raises(HTTPException) as exc_info:
        await user_service.delete_user(session, user, deleted_by=user)
    assert exc_info.value.status_code == 409


async def test_last_admin_can_be_set_to_admin_again(admin_client: AsyncClient, admin_user: User):
    response = await admin_client.patch(f"/api/v1/admin/users/{admin_user.id}/role", json={"role": "admin"})
    assert response.status_code == 200


@pytest.mark.parametrize(("action", "body"), [("role", {"role": "user"}), ("suspend", None)])
async def test_admin_can_be_removed_while_another_remains(
    admin_client: AsyncClient, session: AsyncSession, action: str, body: dict[str, str] | None
):
    other = User(email="other-admin@example.com", status=UserStatus.ACTIVE, role=UserRole.ADMIN)
    session.add(other)
    await session.commit()
    response = await admin_client.patch(f"/api/v1/admin/users/{other.id}/{action}", json=body)
    assert response.status_code == 200
