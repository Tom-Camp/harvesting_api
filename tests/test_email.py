"""The payloads sent to Resend must not carry markup from user-controlled values."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.email.resend import (
    RESEND_API_URL,
    send_invitation_email,
    send_password_reset_email,
    send_site_invitation_email,
)

LINK = '<a href="https://evil.example">Verify your account</a>'
ESCAPED_LINK = "&lt;a href=&quot;https://evil.example&quot;&gt;Verify your account&lt;/a&gt;"
SCRIPT = "<script>alert('x')</script>"
ESCAPED_SCRIPT = "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;"
URL = "https://harvesting.example/invitations/token"


@pytest.fixture
def mock_post() -> Iterator[AsyncMock]:
    response = httpx.Response(200, request=httpx.Request("POST", RESEND_API_URL))
    with patch("app.email.resend.httpx.AsyncClient.post", new=AsyncMock(return_value=response)) as mock:
        yield mock


def sent_payload(mock_post: AsyncMock) -> dict[str, Any]:
    mock_post.assert_awaited_once()
    payload: dict[str, Any] = mock_post.call_args.kwargs["json"]
    return payload


@pytest.mark.parametrize(
    ("garden_name", "inviter_name", "escaped_garden", "escaped_inviter"),
    [(LINK, SCRIPT, ESCAPED_LINK, ESCAPED_SCRIPT), (SCRIPT, LINK, ESCAPED_SCRIPT, ESCAPED_LINK)],
)
async def test_invitation_email_escapes_names(
    mock_post: AsyncMock, garden_name: str, inviter_name: str, escaped_garden: str, escaped_inviter: str
):
    await send_invitation_email("to@example.com", URL, garden_name, inviter_name)

    html = sent_payload(mock_post)["html"]
    assert f"<strong>{escaped_garden}</strong>" in html
    assert f"<p>{escaped_inviter} has invited you" in html
    assert "<script" not in html
    assert html.count("<a ") == 1
    assert f'<a href="{URL}">' in html


async def test_invitation_email_subject_is_single_line_plain_text(mock_post: AsyncMock):
    await send_invitation_email("to@example.com", URL, "Tom & Jo's\r\nBcc: x@example.com", "Jo")

    # Subjects are plain text, so "&" and "'" must not be turned into HTML entities.
    assert (
        sent_payload(mock_post)["subject"]
        == "You've been invited to join Tom & Jo's Bcc: x@example.com on Harvesting.food"
    )


@pytest.mark.parametrize(("name", "escaped"), [(LINK, ESCAPED_LINK), (SCRIPT, ESCAPED_SCRIPT)])
async def test_site_invitation_email_escapes_inviter_name(mock_post: AsyncMock, name: str, escaped: str):
    await send_site_invitation_email("to@example.com", URL, name)

    html = sent_payload(mock_post)["html"]
    assert f"<p>{escaped} has invited you" in html
    assert "<script" not in html
    assert html.count("<a ") == 1


async def test_password_reset_email_escapes_url(mock_post: AsyncMock):
    await send_password_reset_email("to@example.com", 'https://harvesting.example/?a=1&b="><script>')

    html = sent_payload(mock_post)["html"]
    assert '<a href="https://harvesting.example/?a=1&amp;b=&quot;&gt;&lt;script&gt;">' in html
