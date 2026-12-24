import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Column
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, Relationship

from app.models.base import ModelBase
from app.models.plant import NoteLabel

if TYPE_CHECKING:
    from app.models.garden_member import GardenInvitation, GardenMember
    from app.models.plant import Plant
    from app.models.user import User


class GardenNote(ModelBase, table=True):
    note: str
    label: NoteLabel = Field(
        default=NoteLabel.NOTE,
        sa_column=Column(SAEnum(NoteLabel, values_callable=lambda x: [e.value for e in x]), nullable=False),
    )
    garden_id: uuid.UUID = Field(foreign_key="garden.id")
    garden: Garden = Relationship(back_populates="notes")


class Garden(ModelBase, table=True):
    # No ondelete, so that the database refuses to delete a user who still owns gardens. See delete_user().
    user_id: uuid.UUID = Field(foreign_key="user.id", index=True)
    name: str
    slug: str = Field(default="", unique=True, index=True)
    location: str
    description: str | None = None

    user: User = Relationship(back_populates="gardens")
    plants: list[Plant] = Relationship(back_populates="garden", cascade_delete=True)
    notes: list[GardenNote] = Relationship(back_populates="garden", cascade_delete=True)
    members: list[GardenMember] = Relationship(back_populates="garden", cascade_delete=True)
    invitations: list[GardenInvitation] = Relationship(back_populates="garden", cascade_delete=True)
