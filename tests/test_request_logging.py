from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import engine as app_engine
from app.middleware import redact_path
from app.models.garden import Garden
from app.models.user import User
from app.services import garden_member as member_service

REDACTED_PATH = "/api/v1/invitations/[redacted]/accept"


def _app_logs(caplog: pytest.LogCaptureFixture) -> str:
    """Everything logged, except by the httpx test client, which logs the URLs it requests."""
    return "\n".join(
        caplog.handler.format(record) for record in caplog.records if not record.name.startswith("httpx")
    )


async def _invite_token(session: AsyncSession, garden: Garden, email: str) -> str:
    invitation = await member_service.create_invitation(
        session, garden_id=garden.id, invited_by_user_id=garden.user_id, email=email
    )
    return invitation.token


async def test_successful_accept_does_not_log_token(
    session: AsyncSession,
    test_garden: Garden,
    second_user: User,
    second_client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
):
    token = await _invite_token(session, test_garden, second_user.email)
    response = await second_client.post(f"/api/v1/invitations/{token}/accept")
    assert response.status_code == 201
    logs = _app_logs(caplog)
    assert REDACTED_PATH in logs
    assert token not in logs


async def test_unauthenticated_accept_does_not_log_token(
    session: AsyncSession,
    test_garden: Garden,
    second_user: User,
    unauthed_client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
):
    token = await _invite_token(session, test_garden, second_user.email)
    response = await unauthed_client.post(f"/api/v1/invitations/{token}/accept")
    assert response.status_code == 401
    logs = _app_logs(caplog)
    assert REDACTED_PATH in logs
    assert token not in logs


@pytest.mark.parametrize(("suffix", "status_code"), [("/accept", 405), ("", 404)])
async def test_unrouted_request_does_not_log_token(
    client: AsyncClient, caplog: pytest.LogCaptureFixture, suffix: str, status_code: int
):
    response = await client.get(f"/api/v1/invitations/secret-token{suffix}")
    assert response.status_code == status_code
    logs = _app_logs(caplog)
    assert f"/api/v1/invitations/[redacted]{suffix}" in logs
    assert "secret-token" not in logs


async def test_log_lines_during_a_crashing_accept_do_not_contain_token(
    second_client: AsyncClient, caplog: pytest.LogCaptureFixture
):
    """The path is a context variable, so it is added to every structlog line, not only request_handled."""
    from app.main import logger

    async def log_and_crash(*_: object) -> None:
        logger.error("lookup_failed")
        raise RuntimeError("boom")

    with (
        patch(
            "app.api.v1.invitations.member_service.get_invitation_by_token",
            new=AsyncMock(side_effect=log_and_crash),
        ),
        pytest.raises(RuntimeError, match="boom"),
    ):
        await second_client.post("/api/v1/invitations/secret-token/accept")
    logs = _app_logs(caplog)
    assert "lookup_failed" in logs
    assert REDACTED_PATH in logs
    assert "secret-token" not in logs


def test_database_errors_hide_bound_parameters():
    assert app_engine.sync_engine.hide_parameters is True


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/api/v1/gardens/my-garden/members/invite",
        "/api/v1/gardens/invitations",
        "/api/v1/admin/invitations",
        "/api/v1/invitations",
    ],
)
def test_other_paths_are_unchanged(path: str):
    assert redact_path(path) == path


async def test_other_request_paths_are_logged_unchanged(
    client: AsyncClient, test_garden: Garden, caplog: pytest.LogCaptureFixture
):
    path = f"/api/v1/gardens/{test_garden.slug}/members"
    assert (await client.get(path)).status_code == 200
    assert path in _app_logs(caplog)
