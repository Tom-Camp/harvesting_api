import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.schemas.validators import Email


class SiteInvitationCreate(BaseModel):
    email: Email


class SiteInvitationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    invited_email: str
    invited_by_user_id: uuid.UUID
    expires_at: datetime
    accepted_at: datetime | None = None
