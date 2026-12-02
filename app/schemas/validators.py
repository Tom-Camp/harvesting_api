"""Shared validators for request schemas."""

from datetime import UTC, datetime
from typing import Any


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
