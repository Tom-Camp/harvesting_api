import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from app.utils.config import settings

ISSUER = "harvesting-api"
AUDIENCE = "harvesting-api"
_REQUIRED_CLAIMS = ["sub", "iat", "exp", "iss", "aud", "token_version"]


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    token_version: int


def create_access_token(user_id: uuid.UUID, token_version: int) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
        "iss": ISSUER,
        "aud": AUDIENCE,
        "token_version": token_version,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> AccessTokenClaims:
    """Verify the token itself. The caller must still compare ``token_version`` with the user's current one."""
    payload = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer=ISSUER,
        audience=AUDIENCE,
        options={"require": _REQUIRED_CLAIMS},
    )
    return AccessTokenClaims(user_id=uuid.UUID(payload["sub"]), token_version=payload["token_version"])
