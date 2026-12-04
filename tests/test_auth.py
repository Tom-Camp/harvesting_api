from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.site_invitation import SiteInvitation
from app.models.user import User
from app.schemas.user import UserCreate


async def _invite(session: AsyncSession, inviter: User, email: str) -> SiteInvitation:
    invitation = SiteInvitation(
        invited_email=email,
        invited_by_user_id=inviter.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)
    return invitation


async def test_register(unauthed_client: AsyncClient, session: AsyncSession, admin_user: User):
    invitation = await _invite(session, admin_user, "new@example.com")
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": "new@example.com",
            "username": "test_user",
            "password": "SecurePassword1!",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 201
    assert response.json()["message"] == "Registration successful."


async def test_register_duplicate_email(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User, test_user: User
):
    invitation = await _invite(session, admin_user, test_user.email)
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={
            "email": test_user.email,
            "username": "testuser2",
            "password": "SecurePassword1!",
            "invitation_token": invitation.token,
        },
    )
    assert response.status_code == 409


async def test_register_password_too_weak(unauthed_client: AsyncClient):
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={"email": "weak@example.com", "password": "password123"},
    )
    assert response.status_code == 422


async def test_register_password_common_pattern(unauthed_client: AsyncClient):
    response = await unauthed_client.post(
        "/api/v1/auth/register",
        json={"email": "weak2@example.com", "password": "Short1!"},
    )
    assert response.status_code == 422


async def test_login_pending_user(unauthed_client: AsyncClient, session: AsyncSession):
    from app.services import user as user_service

    await user_service.create_user(
        session=session,
        user=UserCreate(
            email="pending@example.com",
            username="pending",
            password="incorrect hoarse tattery pin",
        ),
    )

    response = await unauthed_client.post(
        "/api/v1/auth/login",
        json={"email": "pending@example.com", "password": "incorrect hoarse tattery pin"},
    )
    assert response.status_code == 403
    assert "pending" in response.json()["detail"].lower()


async def test_login_success(unauthed_client: AsyncClient, session: AsyncSession):
    from app.models.user import UserStatus
    from app.services import user as user_service

    user = await user_service.create_user(
        session=session,
        user=UserCreate(
            email="active@example.com",
            username="active",
            password="incorrect hoarse tattery pin",
        ),
    )
    user.status = UserStatus.ACTIVE
    session.add(user)
    await session.commit()

    response = await unauthed_client.post(
        "/api/v1/auth/login",
        json={"email": "active@example.com", "password": "incorrect hoarse tattery pin"},
    )
    assert response.status_code == 200
    assert "access_token" in response.json()


async def test_login_records_first_and_last_login(unauthed_client: AsyncClient, session: AsyncSession):
    from app.models.user import UserStatus
    from app.services import user as user_service

    user = await user_service.create_user(
        session=session,
        user=UserCreate(
            email="firstlogin@example.com",
            username="firstlogin",
            password="incorrect hoarse tattery pin",
        ),
    )
    user.status = UserStatus.ACTIVE
    session.add(user)
    await session.commit()
    assert user.first_login is None
    assert user.last_login is None

    login_payload = {"email": "firstlogin@example.com", "password": "incorrect hoarse tattery pin"}
    response = await unauthed_client.post("/api/v1/auth/login", json=login_payload)
    assert response.status_code == 200

    await session.refresh(user)
    assert user.first_login is not None
    first_login = user.first_login

    response = await unauthed_client.post("/api/v1/auth/login", json=login_payload)
    assert response.status_code == 200

    await session.refresh(user)
    assert user.first_login == first_login
    assert user.last_login is not None
    assert user.last_login >= first_login


async def test_login_wrong_password(unauthed_client: AsyncClient, session: AsyncSession):
    from app.services import user as user_service

    await user_service.create_user(
        session=session,
        user=UserCreate(
            email="user@example.com",
            username="user",
            password="correct horse battery staple",
        ),
    )

    response = await unauthed_client.post(
        "/api/v1/auth/login", json={"email": "user@example.com", "password": "incorrect hoarse tattery pin"}
    )
    assert response.status_code == 401
