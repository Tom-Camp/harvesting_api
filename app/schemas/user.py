import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    HttpUrl,
    UrlConstraints,
    field_serializer,
    field_validator,
)
from zxcvbn import zxcvbn

from app.models.user import UserRole, UserStatus
from app.schemas.validators import Email, OptionalName, Password, Token

_USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,30}$")
_MIN_ZXCVBN_SCORE = 3


def _validate_password_strength(v: str) -> str:
    result = zxcvbn(v)
    if result["score"] < _MIN_ZXCVBN_SCORE:
        warning = result["feedback"].get("warning")
        suggestions = result["feedback"].get("suggestions", [])
        message = warning or (suggestions[0] if suggestions else "Password is too weak")
        raise ValueError(message)
    return v


class UserCreate(BaseModel):
    email: Email
    password: Password
    username: str
    first_name: OptionalName | None = None
    last_name: OptionalName | None = None
    invitation_token: Token | None = None

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        return _validate_password_strength(v)

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str | None) -> str | None:
        if v is not None and not _USERNAME_RE.match(v):
            raise ValueError("Username must be 3–30 characters: lowercase letters, digits, _ or -")  # noqa: RUF001
        return v


class UserLogin(BaseModel):
    email: Email
    password: Password


_PICTURE_MAX = 2048


def _validate_picture_length(v: HttpUrl) -> HttpUrl:
    """UrlConstraints checks the raw input; percent-encoding can make the stored value longer."""
    if len(str(v)) > _PICTURE_MAX:
        raise ValueError(f"must be at most {_PICTURE_MAX} characters once percent-encoded")
    return v


PictureUrl = Annotated[
    HttpUrl,
    UrlConstraints(max_length=_PICTURE_MAX, allowed_schemes=["https"]),
    AfterValidator(_validate_picture_length),
]


class UserUpdate(BaseModel):
    username: str | None = None
    first_name: OptionalName | None = None
    last_name: OptionalName | None = None
    picture: PictureUrl | None = None

    @field_serializer("picture")
    def serialize_picture(self, v: HttpUrl | None) -> str | None:
        """The service writes model_dump() values to a string column."""
        return str(v) if v is not None else None

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str | None) -> str | None:
        if v is not None and not _USERNAME_RE.match(v):
            raise ValueError("Username must be 3–30 characters: letters, digits, _ or -")  # noqa: RUF001
        return v


class SetRoleRequest(BaseModel):
    # Not every UserRole: UNAUTHENTICATED describes a caller without an account.
    role: Literal[UserRole.USER, UserRole.ADMIN]


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    picture: str | None = None
    status: UserStatus
    role: UserRole
    first_login: datetime | None = None
    last_login: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105  # OAuth token type, not a secret


class ForgotPasswordRequest(BaseModel):
    email: Email


class ResetPasswordRequest(BaseModel):
    token: Token
    password: Password

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        return _validate_password_strength(v)
