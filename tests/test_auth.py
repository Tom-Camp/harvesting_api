from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.site_invitation import SiteInvitation
from app.models.user import User, UserRole, UserStatus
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


async def _register(client: AsyncClient, email: str, username: str, token: str) -> Response:
    return await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "username": username,
            "password": "SecurePassword1!",
            "invitation_token": token,
        },
    )


@pytest.mark.parametrize("email", ["testuser@example.com", "TestUser@Example.com"])
async def test_register_duplicate_email_matches_invalid_invitation(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User, test_user: User, email: str
):
    """The response must not reveal that the email has an account."""
    invitation = await _invite(session, admin_user, test_user.email)
    duplicate = await _register(unauthed_client, email, "testuser2", invitation.token)
    invalid = await _register(unauthed_client, "nobody@example.com", "testuser3", "not-a-token")

    assert duplicate.status_code == invalid.status_code == 400
    assert duplicate.json() == invalid.json()
    await session.refresh(invitation)
    assert invitation.accepted_at is None


async def test_register_duplicate_email_containing_username(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    """Database errors can quote the email, so the word "username" in one must not look like a taken username."""
    session.add(User(email="username@example.com", status=UserStatus.ACTIVE))
    invitation = await _invite(session, admin_user, "username@example.com")
    response = await _register(unauthed_client, "username@example.com", "freename", invitation.token)
    assert response.status_code == 400


async def test_register_stores_lowercase_email(
    unauthed_client: AsyncClient, session: AsyncSession, admin_user: User
):
    invitation = await _invite(session, admin_user, "bob@example.com")
    response = await _register(unauthed_client, "Bob@Example.com", "bob", invitation.token)
    assert response.status_code == 201
    result = await session.execute(select(User.email).where(User.username == "bob"))
    assert result.scalar_one() == "bob@example.com"


@pytest.mark.parametrize("login_email", ["bob@example.com", "Bob@Example.com", "BOB@EXAMPLE.COM"])
async def test_login_ignores_email_case(
    unauthed_client: AsyncClient, session: AsyncSession, login_email: str
):
    from app.services import user as user_service

    await user_service.create_user(
        session=session,
        user=UserCreate(email="Bob@Example.com", username="bob", password="incorrect hoarse tattery pin"),
        initial_status=UserStatus.ACTIVE,
    )
    response = await unauthed_client.post(
        "/api/v1/auth/login", json={"email": login_email, "password": "incorrect hoarse tattery pin"}
    )
    assert response.status_code == 200


async def test_database_rejects_emails_that_differ_only_by_case(session: AsyncSession, test_user: User):
    session.add(User(email=test_user.email.upper()))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_ensure_admin_ignores_email_case(session: AsyncSession, pending_user: User):
    from app.services import user as user_service

    await user_service.ensure_admin(session, "Pending@Example.com")
    user = await session.get(User, pending_user.id)
    assert user is not None
    assert user.role == UserRole.ADMIN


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
