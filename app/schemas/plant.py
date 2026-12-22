import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from app.models.plant import NoteLabel, PlantType, UnitType
from app.schemas.validators import (
    OptionalName,
    RequiredName,
    RequiredText,
    reject_null,
    validate_past_aware_datetime,
)


class NoteCreate(BaseModel):
    note: RequiredText
    label: NoteLabel = NoteLabel.NOTE


class NoteUpdate(BaseModel):
    note: RequiredText | None = None
    label: NoteLabel | None = None

    # `note` is nullable on plant notes; `label` is not.
    _not_null = field_validator("label", mode="before")(reject_null)


class NoteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    note: str | None
    label: NoteLabel
    created_at: datetime
    updated_at: datetime


class CareInfoRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    planting: str | None
    care: str | None
    harvesting: str | None
    latin_name: str | None
    summary: str | None
    created_at: datetime
    updated_at: datetime


class HarvestCreate(BaseModel):
    amount: int
    unit: UnitType


class HarvestUpdate(BaseModel):
    created_at: datetime | None = None
    amount: int | None = None
    unit: UnitType | None = None

    _not_null = field_validator("created_at", "amount", "unit", mode="before")(reject_null)
    _created_at = field_validator("created_at")(validate_past_aware_datetime)


class HarvestRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    amount: int
    unit: UnitType
    created_at: datetime
    updated_at: datetime


class PlantCreate(BaseModel):
    plant_type: PlantType
    species: RequiredName
    variety: OptionalName | None = None
    plot: OptionalName | None = None
    planted_date: datetime | None = None


class PlantRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    garden_id: uuid.UUID
    plant_type: PlantType
    species: str
    variety: str | None = None
    latin_name: str | None = None
    harvest_unit: UnitType | None = None
    notes: list[NoteRead] | None = None
    harvests: list[HarvestRead] | None = None
    care_info: CareInfoRead | None
    plot: str | None = None
    planted_date: datetime | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PlantUpdate(BaseModel):
    variety: OptionalName | None = None
    plot: OptionalName | None = None
    planted_date: datetime | None = None
