from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.auth.passwords import hash_password
from app.models.password_reset import PasswordResetToken
from app.models.user import User
from app.services.user import revoke_access_tokens


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    result = await session.execute(select(User).where(User.email == email))
    return result.scalar_one_or_none()


async def create_reset_token(session: AsyncSession, user: User) -> PasswordResetToken:
    token = PasswordResetToken(user_id=user.id)
    session.add(token)
    await session.commit()
    await session.refresh(token)
    return token


async def get_valid_token(session: AsyncSession, token: str) -> PasswordResetToken | None:
    result = await session.execute(select(PasswordResetToken).where(PasswordResetToken.token == token))
    record: PasswordResetToken | None = result.scalar_one_or_none()
    if not record:
        return None
    if record.used_at is not None:
        return None
    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at < datetime.now(UTC):
        return None
    return record


async def consume_token(session: AsyncSession, record: PasswordResetToken, new_password: str) -> User | None:
    """Set the new password and invalidate the user's JWTs and all their outstanding reset tokens.

    Returns None if another request used or invalidated the token first.
    """
    # The lock makes concurrent resets for one user take turns; the refresh then shows what an earlier one did.
    user = await session.get(User, record.user_id, with_for_update=True, populate_existing=True)
    await session.refresh(record)
    if not user or record.used_at is not None:
        await session.rollback()
        return None
    user.password_hash = hash_password(new_password)
    revoke_access_tokens(user)
    session.add(user)
    await session.execute(
        update(PasswordResetToken)
        .where(col(PasswordResetToken.user_id) == user.id, col(PasswordResetToken.used_at).is_(None))
        .values(used_at=datetime.now(UTC))
    )
    await session.commit()
    await session.refresh(user)
    return user
