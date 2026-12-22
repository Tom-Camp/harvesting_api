import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tokens import create_access_token
from app.db import get_session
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
    # Registration is invite-only: every failure gets the same response, before any DB write.
    invalid = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired invitation")
    if not user.invitation_token:
        raise invalid
    invitation = await site_invitation_service.get_site_invitation_by_token(session, user.invitation_token)
    if not invitation:
        raise invalid
    reason = site_invitation_service.validate_invitation(invitation, str(user.email))
    if reason:
        logger.info("Rejected registration for invitation_id=%s: %s", invitation.id, reason)
        raise invalid

    try:
        new_user = await user_service.register_invited_user(session, user, invitation)
    except IntegrityError as exc:
        detail = (
            "Username already taken" if "username" in str(exc.orig).lower() else "Email already registered"
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc

    await member_service.accept_pending_invitations(session, new_user)
    return {"message": "Registration successful."}


@router.post("/login", response_model=TokenResponse, dependencies=[Depends(LimitByIP(login_limiter))])
async def login(
    data: UserLogin,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    login_backoff.attempt(str(data.email))
    user = await user_service.authenticate(session=session, user_data=data)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    login_backoff.clear(str(data.email))
    if user.status == UserStatus.SUSPENDED:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account suspended")
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account pending approval")
    await member_service.accept_pending_invitations(session, user)
    await user_service.record_login(session, user)
    return TokenResponse(access_token=create_access_token(user.id))


@router.post(
    "/forgot-password",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(LimitByIP(forgot_password_limiter))],
)
async def forgot_password(
    data: ForgotPasswordRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    # Counted before the lookup, so that a 429 does not reveal whether the email is registered.
    forgot_password_email_limiter.check(str(data.email).lower())
    user = await reset_service.get_user_by_email(session, str(data.email))
    if user:
        # Only registered emails get here, so an error that escapes would reveal that the account exists.
        user_id = user.id  # read now: a rollback expires the user, and reading it then needs a reload
        try:
            token = await reset_service.create_reset_token(session, user)
            reset_url = f"{settings.app_base_url}/auth/reset-password?token={token.token}"
            await send_password_reset_email(user.email, reset_url)
        # asyncpg raises a plain OSError when it cannot connect; SQLAlchemy does not wrap it.
        except SQLAlchemyError, OSError:
            logger.exception("Password reset token creation failed for user_id=%s", user_id)
            await session.rollback()
        except httpx.HTTPError:
            logger.exception("Password reset email failed for user_id=%s", user_id)
        # Deliberately broad, for the reason above. Known cases: asyncpg's own errors when Postgres refuses
        # a connection, and errors raised while building the email request (e.g. a malformed API key).
        except Exception:
            logger.exception("Password reset failed for user_id=%s: unexpected error", user_id)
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
    record = await reset_service.get_valid_token(session, data.token)
    if not record:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired reset token")
    user = await reset_service.consume_token(session, record, data.password)
    if user:
        login_backoff.clear(user.email)
    return {"message": "Password reset successful."}
