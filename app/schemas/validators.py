"""Shared validators for request schemas."""

from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import AfterValidator, EmailStr, StringConstraints

# Limits for user-supplied strings. Values are stripped first, as they are when a model is saved, so a
# whitespace-only value fails a Required* type. Optional text may be empty: PATCH ignores null on some
# schemas, so "" is how a client clears it.
_NAME_MAX = 100
_LOCATION_MAX = 200
_TEXT_MAX = 5_000

RequiredName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=_NAME_MAX)]
OptionalName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=_NAME_MAX)]
RequiredLocation = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=_LOCATION_MAX)
]
RequiredText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=_TEXT_MAX)]
OptionalText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=_TEXT_MAX)]

# Emails are stored and compared in lowercase, so that Bob@x.com and bob@x.com are one account. Use this rather than
# EmailStr in every request schema: lookups match exactly.
Email = Annotated[EmailStr, AfterValidator(str.lower)]

# Invitation and reset tokens are 43 characters (secrets.token_urlsafe(32)).
Token = Annotated[str, StringConstraints(max_length=255)]

_PASSWORD_MAX_BYTES = 72


def _validate_password_length(v: str) -> str:
    """bcrypt raises on anything longer than 72 bytes, which is fewer characters if some are not ASCII."""
    if len(v.encode()) > _PASSWORD_MAX_BYTES:
        raise ValueError(f"must be at most {_PASSWORD_MAX_BYTES} bytes")
    return v


Password = Annotated[
    str, StringConstraints(max_length=_PASSWORD_MAX_BYTES), AfterValidator(_validate_password_length)
]


def reject_null(v: Any) -> Any:
    """Reject an explicit ``null`` for a field that is optional but not nullable.

    PATCH schemas declare fields as ``X | None = None`` so they can be omitted; services
    apply ``model_dump(exclude_unset=True)``, so an explicit ``null`` would otherwise be
    written to a NOT NULL column.
    """
    if v is None:
        raise ValueError("may be omitted but cannot be null")
    return v


def validate_past_aware_datetime(v: datetime | None) -> datetime | None:
    """Require a timezone-aware datetime that is not in the future, normalized to UTC."""
    if v is None:
        return v
    if v.tzinfo is None or v.utcoffset() is None:
        raise ValueError("must include a timezone offset")
    v = v.astimezone(UTC)
    if v > datetime.now(UTC):
        raise ValueError("cannot be in the future")
    return v
