import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Column, DateTime
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, Relationship

from app.models.base import ModelBase

if TYPE_CHECKING:
    from app.models.garden import Garden


class PlantType(StrEnum):
    HERB = "herb"
    VEGETABLE = "vegetable"
    FRUIT = "fruit"
    FLOWER = "flower"
    SHRUB = "shrub"
    TREE = "tree"
    VINE = "vine"


class NoteLabel(StrEnum):
    MILESTONE = "milestone"
    PEST = "pest"
    NOTE = "note"
    ACTION = "action"
    HARVEST = "harvest"


class UnitType(StrEnum):
    ITEMS = "items"
    GRAM = "g"
    KILOGRAM = "kg"
    OUNCE = "oz"
    POUND = "lb"
    BUNCHES = "bunches"
    BAGS = "bags"
    JARS = "jars"
    OTHER = "other"


class Note(ModelBase, table=True):
    note: str | None
    label: NoteLabel = Field(
        default=NoteLabel.NOTE,
        sa_column=Column(SAEnum(NoteLabel, values_callable=lambda x: [e.value for e in x]), nullable=False),
    )
    plant_id: uuid.UUID = Field(foreign_key="plant.id")
    plant: Plant = Relationship(back_populates="notes")


class Harvest(ModelBase, table=True):
    amount: int
    unit: UnitType = Field(
        sa_column=Column(SAEnum(UnitType, values_callable=lambda x: [e.value for e in x]))
    )
    plant_id: uuid.UUID = Field(foreign_key="plant.id")
    plant: Plant = Relationship(back_populates="harvests")


class CareInfo(ModelBase, table=True):
    planting: str | None
    care: str | None
    harvesting: str | None
    summary: str | None
    latin_name: str | None
    # The care route can leave two rows for one plant if it is called twice at once. Plant.care_info only holds one
    # of them, so the database has to delete the other.
    plant_id: uuid.UUID = Field(foreign_key="plant.id", ondelete="CASCADE")
    plant: Plant = Relationship(back_populates="care_info")


class Plant(ModelBase, table=True):
    plant_type: PlantType = Field(
        sa_column=Column(SAEnum(PlantType, values_callable=lambda x: [e.value for e in x]))
    )
    species: str
    variety: str | None = None
    latin_name: str | None = None
    harvest_unit: UnitType | None = Field(
        default=None,
        sa_column=Column(SAEnum(UnitType, values_callable=lambda x: [e.value for e in x]), nullable=True),
    )
    planted_date: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    archived_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    plot: str | None = None
    notes: list[Note] = Relationship(back_populates="plant", cascade_delete=True)
    harvests: list[Harvest] = Relationship(back_populates="plant", cascade_delete=True)
    care_info: CareInfo | None = Relationship(back_populates="plant", cascade_delete=True)
    garden_id: uuid.UUID = Field(foreign_key="garden.id")
    garden: Garden = Relationship(back_populates="plants")
