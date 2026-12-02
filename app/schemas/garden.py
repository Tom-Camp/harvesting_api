import uuid
from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from app.models.plant import NoteLabel


class GardenCreate(BaseModel):
    name: str
    location: str
    description: str | None = None


class GardenUpdate(BaseModel):
    name: str | None = None
    location: str | None = None
    description: str | None = None


class GardenNoteCreate(BaseModel):
    note: str
    label: NoteLabel = NoteLabel.NOTE


class GardenNoteUpdate(BaseModel):
    created_at: datetime | None = None
    note: str | None = None
    label: NoteLabel | None = None

    @model_validator(mode="after")
    def reject_explicit_null(self) -> Self:
        nulls = sorted(name for name in self.model_fields_set if getattr(self, name) is None)
        if nulls:
            raise ValueError(f"{', '.join(nulls)} cannot be null")
        return self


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
