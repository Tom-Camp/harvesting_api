import logging
from html import escape

import httpx

from app.utils.config import settings

logger = logging.getLogger(__name__)

RESEND_API_URL = "https://api.resend.com/emails"


def _single_line(value: str) -> str:
    """Collapse whitespace, including CR/LF, so user-controlled text can't inject email headers."""
    return " ".join(value.split())


async def send_invitation_email(to_email: str, invite_url: str, garden_name: str, inviter_name: str) -> None:
    payload = {
        "from": settings.resend_from_email,
        "to": [to_email],
        "subject": _single_line(f"You've been invited to join {garden_name} on Harvesting.food"),
        "html": (
            f"<p>{escape(inviter_name)} has invited you to join <strong>{escape(garden_name)}</strong> on Harvesting.Food.</p>"
            f'<p><a href="{escape(invite_url)}">Accept your invitation</a></p>'
            "<p>This link expires in 7 days. If you did not expect this invitation, you can ignore this email.</p>"
        ),
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(
            RESEND_API_URL,
            json=payload,
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            timeout=10,
        )
        response.raise_for_status()


async def send_site_invitation_email(to_email: str, invite_url: str, inviter_name: str) -> None:
    payload = {
        "from": settings.resend_from_email,
        "to": [to_email],
        "subject": "You've been invited to join Harvesting.food",
        "html": (
            f"<p>{escape(inviter_name)} has invited you to join <strong>Harvesting.Food</strong>.</p>"
            f'<p><a href="{escape(invite_url)}">Create your account</a></p>'
            "<p>This link expires in 7 days. If you did not expect this invitation, you can ignore this email.</p>"
        ),
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(
            RESEND_API_URL,
            json=payload,
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            timeout=10,
        )
        response.raise_for_status()


async def send_password_reset_email(to_email: str, reset_url: str) -> None:
    payload = {
        "from": settings.resend_from_email,
        "to": [to_email],
        "subject": "Reset your Harvesting.food password",
        "html": (
            "<p>You requested a password reset for your Harvesting.Food account.</p>"
            f'<p><a href="{escape(reset_url)}">Reset your password</a></p>'
            "<p>This link expires in 60 minutes. If you did not request this, you can ignore this email.</p>"
        ),
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(
            RESEND_API_URL,
            json=payload,
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            timeout=10,
        )
        response.raise_for_status()
