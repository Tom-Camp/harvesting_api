import logging
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import GardenAccess, require_garden_member, require_garden_owner
from app.db import get_session
from app.email.resend import send_invitation_email
from app.models.garden_member import GardenMemberRole
from app.rate_limit import LimitByUser, garden_invite_limiter
from app.schemas.garden_member import GardenInvitationRead, GardenMemberInvite, GardenMemberRead
from app.services import garden_member as member_service
from app.utils.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/gardens/{slug}/members", tags=["members"])


@router.get("", response_model=list[GardenMemberRead])
async def list_members(
    access: GardenAccess = Depends(require_garden_member),
    session: AsyncSession = Depends(get_session),
) -> list[GardenMemberRead]:
    members = await member_service.list_members(session, access.garden.id)
    return [GardenMemberRead.model_validate(m) for m in members]


@router.post(
    "/invite",
    response_model=GardenInvitationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(LimitByUser(garden_invite_limiter))],
)
async def invite_member(
    data: GardenMemberInvite,
    access: GardenAccess = Depends(require_garden_owner),
    session: AsyncSession = Depends(get_session),
) -> GardenInvitationRead:
    invitation = await member_service.create_invitation(
        session,
        garden_id=access.garden.id,
        invited_by_user_id=access.user.id,
        email=data.email,
    )
    invite_url = f"{settings.app_base_url}/invitations/{invitation.token}"
    inviter_name = (
        " ".join(filter(None, [access.user.first_name, access.user.last_name])) or access.user.email
    )
    try:
        await send_invitation_email(data.email, invite_url, access.garden.name, inviter_name)
    except httpx.HTTPError:
        logger.exception("Garden invitation email failed for invitation_id=%s", invitation.id)
    # Deliberately broad: the invitation is already committed, so a failed email must not fail the request.
    except Exception:
        logger.exception(
            "Garden invitation email failed for invitation_id=%s: unexpected error", invitation.id
        )
    return GardenInvitationRead.model_validate(invitation)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: uuid.UUID,
    access: GardenAccess = Depends(require_garden_owner),
    session: AsyncSession = Depends(get_session),
) -> None:
    member = await member_service.get_membership(session, access.garden.id, user_id)
    if not member:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    if member.role == GardenMemberRole.OWNER:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot remove the garden owner")
    await member_service.remove_member(session, member)
