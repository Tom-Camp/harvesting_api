import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from app.models.plant import NoteLabel
from app.schemas.validators import (
    OptionalText,
    RequiredLocation,
    RequiredName,
    RequiredText,
    reject_null,
    validate_past_aware_datetime,
)


class GardenCreate(BaseModel):
    name: RequiredName
    location: RequiredLocation
    description: OptionalText | None = None


class GardenUpdate(BaseModel):
    name: RequiredName | None = None
    location: RequiredLocation | None = None
    description: OptionalText | None = None


class GardenNoteCreate(BaseModel):
    note: RequiredText
    label: NoteLabel = NoteLabel.NOTE


class GardenNoteUpdate(BaseModel):
    created_at: datetime | None = None
    note: RequiredText | None = None
    label: NoteLabel | None = None

    _not_null = field_validator("created_at", "note", "label", mode="before")(reject_null)
    _created_at = field_validator("created_at")(validate_past_aware_datetime)


class GardenNoteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    note: str
    label: NoteLabel
    created_at: datetime
    updated_at: datetime


class GardenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    slug: str
    location: str
    description: str | None = None
    notes: list[GardenNoteRead] | None = None
    created_at: datetime
    updated_at: datetime
