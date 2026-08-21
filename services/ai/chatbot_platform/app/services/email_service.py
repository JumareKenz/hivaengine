"""Transactional email via Resend — team invites today, notifications (Phase 7) later.

Kept to one function so the provider is a config change, not a rewrite, if this ever needs to move
off Resend. With no RESEND_API_KEY configured, sends are logged instead of attempted — the same
graceful-degradation shape this codebase already uses for optional external dependencies (e.g.
NullEventPublisher when NATS_URL is unset), so local/dev runs never need a real Resend account.
"""

import logging

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_RESEND_API_URL = "https://api.resend.com/emails"


async def send_email(to: str, subject: str, html: str) -> bool:
    """Returns True if the send was attempted and accepted by Resend, False otherwise (including
    the no-API-key case). Never raises — a failed invite/notification email should not fail the
    request that triggered it; the caller decides whether that's acceptable per call site."""
    if not settings.RESEND_API_KEY:
        logger.info(
            "RESEND_API_KEY not configured — logging email instead of sending. to=%s subject=%r html=%s",
            to, subject, html,
        )
        return False

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                _RESEND_API_URL,
                headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
                json={
                    "from": settings.RESEND_FROM_EMAIL,
                    "to": [to],
                    "subject": subject,
                    "html": html,
                },
            )
            response.raise_for_status()
            return True
    except httpx.HTTPError as exc:
        logger.error("Resend send failed. to=%s subject=%r error=%s", to, subject, exc)
        return False
