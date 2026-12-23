import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest

from app.auth.tokens import AUDIENCE, ISSUER, create_access_token, decode_access_token
from app.utils.config import settings


def _encode(secret: str = settings.jwt_secret, **overrides: Any) -> str:
    """A valid token, except for the overrides. An override of None leaves the claim out."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(minutes=60),
        "iss": ISSUER,
        "aud": AUDIENCE,
        "token_version": 0,
    } | overrides
    return jwt.encode({k: v for k, v in payload.items() if v is not None}, secret, algorithm="HS256")


def test_create_and_decode_access_token():
    user_id = uuid.uuid4()
    claims = decode_access_token(create_access_token(user_id, 3))
    assert claims.user_id == user_id
    assert claims.token_version == 3


def test_decode_access_token_invalid():
    with pytest.raises(jwt.PyJWTError):
        decode_access_token("not.a.valid.token")


def test_decode_access_token_wrong_secret():
    with pytest.raises(jwt.InvalidSignatureError):
        decode_access_token(_encode(secret="wrong-secret-that-is-long-enough-for-hs256"))


def test_decode_access_token_expired():
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_access_token(_encode(exp=datetime.now(UTC) - timedelta(hours=1)))


def test_decode_access_token_wrong_issuer():
    with pytest.raises(jwt.InvalidIssuerError):
        decode_access_token(_encode(iss="someone-else"))


def test_decode_access_token_wrong_audience():
    with pytest.raises(jwt.InvalidAudienceError):
        decode_access_token(_encode(aud="someone-else"))


@pytest.mark.parametrize("claim", ["sub", "iat", "exp", "iss", "aud", "token_version"])
def test_decode_access_token_missing_claim(claim: str):
    decode_access_token(_encode())  # valid with every claim present
    overrides: dict[str, Any] = {claim: None}
    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_access_token(_encode(**overrides))
