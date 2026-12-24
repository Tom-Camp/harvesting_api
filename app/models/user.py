from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Column, DateTime, Index, text
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, Relationship

from app.models.base import ModelBase

if TYPE_CHECKING:
    from app.models.garden import Garden
    from app.models.garden_member import GardenMember


class UserStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    SUSPENDED = "suspended"


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"
    UNAUTHENTICATED = "unauthenticated"


class User(ModelBase, table=True):
    # Request schemas lowercase emails; this index also covers rows written any other way.
    __table_args__ = (Index("ix_user_email_lower", text("lower(email)"), unique=True),)

    email: str = Field(unique=True, index=True)
    username: str | None = Field(default=None, unique=True, index=True)
    password_hash: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    picture: str | None = None
    status: UserStatus = Field(
        default=UserStatus.PENDING,
        sa_column=Column(
            SAEnum(UserStatus, values_callable=lambda x: [e.value for e in x]),
            nullable=False,
        ),
    )
    role: UserRole = Field(
        default=UserRole.USER,
        sa_column=Column(
            SAEnum(UserRole, values_callable=lambda x: [e.value for e in x]),
            nullable=False,
        ),
    )
    # Copied into each JWT; a token is only valid while the two match. See revoke_access_tokens().
    token_version: int = Field(default=0, nullable=False, sa_column_kwargs={"server_default": text("0")})
    first_login: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_login: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )

    # passive_deletes="all": when a user is deleted, leave these rows to the foreign keys instead of setting
    # their user_id to NULL.
    gardens: list[Garden] = Relationship(back_populates="user", passive_deletes="all")
    memberships: list[GardenMember] = Relationship(back_populates="user", passive_deletes="all")
