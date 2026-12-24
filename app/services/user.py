import uuid
from datetime import UTC, datetime

import structlog
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, func, or_, select

from app.auth.passwords import hash_password, verify_password
from app.models.garden import Garden
from app.models.garden_member import GardenInvitation
from app.models.site_invitation import SiteInvitation
from app.models.user import User, UserRole, UserStatus
from app.schemas.user import UserCreate, UserLogin

logger = structlog.get_logger()


def _build_user(user: UserCreate, status: UserStatus) -> User:
    return User(
        email=user.email,
        password_hash=hash_password(user.password),
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
        status=status,
    )


async def create_user(
    session: AsyncSession,
    user: UserCreate,
    initial_status: UserStatus = UserStatus.PENDING,
) -> User:
    """Create a user directly, with no invitation check. For scripts and tests, not the register route."""
    db_user = _build_user(user, initial_status)
    session.add(db_user)
    await session.commit()
    await session.refresh(db_user)
    return db_user


async def register_invited_user(session: AsyncSession, user: UserCreate, invitation: SiteInvitation) -> User:
    """Create an active user and consume their site invitation in one transaction.

    The caller must already have validated the invitation against ``user.email``.
    """
    db_user = _build_user(user, UserStatus.ACTIVE)
    session.add(db_user)
    invitation.accepted_at = datetime.now(UTC)
    session.add(invitation)
    try:
        await session.commit()
    except SQLAlchemyError:
        await session.rollback()
        raise
    await session.refresh(db_user)
    return db_user


async def authenticate(session: AsyncSession, user_data: UserLogin) -> User | None:
    result = await session.execute(select(User).where(User.email == user_data.email))
    user: User | None = result.scalar_one_or_none()
    if not user or not user.password_hash:
        return None
    if not verify_password(user_data.password, user.password_hash):
        return None
    return user


async def record_login(session: AsyncSession, user: User) -> User:
    now = datetime.now(UTC)
    if user.first_login is None:
        user.first_login = now
    user.last_login = now
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await session.get(User, user_id)


async def list_users(session: AsyncSession) -> list[User]:
    result = await session.execute(select(User).order_by(col(User.created_at)))
    return list(result.scalars().all())


async def _ensure_not_last_admin(session: AsyncSession, user: User) -> None:
    """Refuse (409) to take admin access from the only active admin. Call it in the transaction that does so."""
    # The row locks make concurrent removals take turns, so that two admins can't remove each other. Ordered so
    # that they lock in the same sequence and can't deadlock.
    result = await session.execute(
        select(User.id)
        .where(User.role == UserRole.ADMIN, User.status == UserStatus.ACTIVE)
        .order_by(col(User.id))
        .with_for_update()
    )
    if list(result.scalars().all()) == [user.id]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Cannot remove the last active admin"
        )


async def lock_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Lock the user's row until the transaction ends, or raise a 404 if they have been deleted.

    Call it before writing to several of the user's rows, so that it takes turns with delete_user() instead of
    deadlocking with it.
    """
    result = await session.execute(select(User.id).where(User.id == user_id).with_for_update())
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")


async def delete_user(session: AsyncSession, user: User, *, deleted_by: User, cascade: bool = False) -> None:
    """Delete a user, with their memberships, password reset tokens and pending invitations, both sent and received.

    Accepted invitations that they sent are kept, without the inviter. If the user owns gardens, this
    refuses (409) unless ``cascade`` is set, which deletes the gardens for all of their members.
    """
    user_id, email, deleted_by_id = user.id, user.email, deleted_by.id
    await _ensure_not_last_admin(session, user)
    # The lock stops the user from creating a garden between the check below and the deletion.
    await lock_user(session, user_id)

    result = await session.execute(
        select(Garden).where(Garden.user_id == user_id).order_by(col(Garden.name))
    )
    gardens = list(result.scalars().all())
    if gardens and not cascade:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "User owns gardens",
                "gardens": [{"id": str(g.id), "name": g.name, "slug": g.slug} for g in gardens],
            },
        )
    garden_ids = [str(g.id) for g in gardens]
    # Covers the whole block, not just the commit: later statements flush the garden deletions.
    try:
        for garden in gardens:
            await session.delete(garden)
        for invitation in (GardenInvitation, SiteInvitation):
            await session.execute(
                delete(invitation).where(
                    col(invitation.accepted_at).is_(None),
                    or_(
                        col(invitation.invited_by_user_id) == user_id,
                        func.lower(col(invitation.invited_email)) == email.lower(),
                    ),
                )
            )
        # The foreign keys take care of the remaining rows.
        await session.delete(user)
        await session.commit()
    except IntegrityError as exc:
        # The gardens' contents aren't locked, so another member can add to them during the deletion.
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The user's data changed during the deletion. Please try again.",
        ) from exc
    logger.info(
        "user_deleted",
        user_id=str(user_id),
        deleted_by=str(deleted_by_id),
        deleted_garden_ids=garden_ids,
    )


async def get_user_by_username(session: AsyncSession, username: str) -> User | None:
    result = await session.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


async def update_user(session: AsyncSession, user: User, data) -> User:
    updates = data.model_dump(exclude_none=True)
    if "username" in updates and updates["username"] != user.username:
        existing = await get_user_by_username(session, updates["username"])
        if existing:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already taken")
    for key, value in updates.items():
        setattr(user, key, value)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def approve_user(session: AsyncSession, user: User) -> User:
    user.status = UserStatus.ACTIVE
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


def revoke_access_tokens(user: User) -> None:
    """Invalidate every JWT issued to the user so far. The caller must commit, then refresh the user."""
    # Incremented by the database, so that concurrent revocations cannot overwrite each other.
    user.token_version = col(User.token_version) + 1  # type: ignore[assignment]


async def suspend_user(session: AsyncSession, user: User) -> User:
    await _ensure_not_last_admin(session, user)
    user.status = UserStatus.SUSPENDED
    revoke_access_tokens(user)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def set_role(session: AsyncSession, user: User, role: UserRole) -> User:
    if role != UserRole.ADMIN:
        await _ensure_not_last_admin(session, user)
    if user.role != role:
        user.role = role
        revoke_access_tokens(user)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def ensure_admin(session: AsyncSession, email: str) -> None:
    """Startup bootstrap: promote the admin_email user if they already exist."""
    email = email.lower()  # comes from settings, so no schema has normalised it
    try:
        result = await session.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()
        if user and (user.status != UserStatus.ACTIVE or user.role != UserRole.ADMIN):
            user.status = UserStatus.ACTIVE
            if user.role != UserRole.ADMIN:
                user.role = UserRole.ADMIN
                revoke_access_tokens(user)
            session.add(user)
            await session.commit()
            logger.info("admin_bootstrapped", email=email)
    except SQLAlchemyError:
        logger.warning("admin_bootstrap_skipped", email=email)
