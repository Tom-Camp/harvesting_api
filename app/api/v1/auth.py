import logging

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.tokens import create_access_token
from app.db import get_session, get_session_factory
from app.email.resend import send_password_reset_email
from app.models.user import UserStatus
from app.rate_limit import (
    LimitByIP,
    forgot_password_email_limiter,
    forgot_password_limiter,
    login_backoff,
    login_limiter,
    register_limiter,
    reset_password_limiter,
)
from app.schemas.user import (
    ForgotPasswordRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserCreate,
    UserLogin,
)
from app.services import garden_member as member_service
from app.services import password_reset as reset_service
from app.services import site_invitation as site_invitation_service
from app.services import user as user_service
from app.utils.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register", status_code=status.HTTP_201_CREATED, dependencies=[Depends(LimitByIP(register_limiter))]
)
async def register(
    user: UserCreate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    # Registration is invite-only: every failure except a taken username gets the same response.
    invalid = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired invitation")
    if not user.invitation_token:
        raise invalid
    invitation = await site_invitation_service.get_site_invitation_by_token(session, user.invitation_token)
    if not invitation:
        raise invalid
    reason = site_invitation_service.validate_invitation(invitation, user.email)
    if reason:
        logger.info("Rejected registration for invitation_id=%s: %s", invitation.id, reason)
        raise invalid

    invitation_id = invitation.id  # read now: a rollback expires the invitation
    try:
        new_user = await user_service.register_invited_user(session, user, invitation)
    except IntegrityError as exc:
        # Looked up rather than read from the error, whose text can include the submitted email.
        if await user_service.get_user_by_username(session, user.username):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Username already taken"
            ) from exc
        # The email has an account. Usernames are public, but that must not be revealed.
        logger.info("Rejected registration for invitation_id=%s: email already registered", invitation_id)
        raise invalid from exc

    await member_service.accept_pending_invitations(session, new_user)
    return {"message": "Registration successful."}


@router.post("/login", response_model=TokenResponse, dependencies=[Depends(LimitByIP(login_limiter))])
async def login(
    data: UserLogin,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    login_backoff.attempt(data.email)
    user = await user_service.authenticate(session=session, user_data=data)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    login_backoff.clear(data.email)
    if user.status == UserStatus.SUSPENDED:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account suspended")
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account pending approval")
    # Created before the calls below reload the user: if a password reset commits meanwhile, this login used the old
    # password and must not pick up the new token_version.
    access_token = create_access_token(user.id, user.token_version)
    await member_service.accept_pending_invitations(session, user)
    await user_service.record_login(session, user)
    return TokenResponse(access_token=access_token)


async def _send_password_reset(session_factory: async_sessionmaker[AsyncSession], email: str) -> None:
    """Email a reset link if the address is registered. Logs failures by user ID, never by email."""
    user_id = None
    try:
        async with session_factory() as session:
            user = await reset_service.get_user_by_email(session, email)
            if not user:
                return
            user_id = user.id
            token = await reset_service.create_reset_token(session, user)
        reset_url = f"{settings.app_base_url}/auth/reset-password?token={token.token}"
        await send_password_reset_email(user.email, reset_url)
    # asyncpg raises a plain OSError when it cannot connect; SQLAlchemy does not wrap it.
    except SQLAlchemyError, OSError:
        logger.exception("Password reset token creation failed for user_id=%s", user_id)
    except httpx.HTTPError:
        logger.exception("Password reset email failed for user_id=%s", user_id)
    # Deliberately broad: nothing above a background task handles its errors. Known cases: asyncpg's own errors when
    # Postgres refuses a connection, and errors raised while building the email request (e.g. a malformed API key).
    except Exception:
        logger.exception("Password reset failed for user_id=%s: unexpected error", user_id)


@router.post(
    "/forgot-password",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(LimitByIP(forgot_password_limiter))],
)
async def forgot_password(
    data: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict[str, str]:
    # Counted before the lookup, so that a 429 does not reveal whether the email is registered.
    forgot_password_email_limiter.check(data.email)
    # Even the lookup waits until the response is sent, so its timing cannot reveal whether the account exists.
    background_tasks.add_task(_send_password_reset, session_factory, data.email)
    return {"message": "If that email is registered you will receive a reset link shortly."}


@router.post(
    "/reset-password",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(LimitByIP(reset_password_limiter))],
)
async def reset_password(
    data: ResetPasswordRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    invalid = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired reset token")
    record = await reset_service.get_valid_token(session, data.token)
    if not record:
        raise invalid
    user = await reset_service.consume_token(session, record, data.password)
    if not user:
        raise invalid
    login_backoff.clear(user.email)
    return {"message": "Password reset successful."}
