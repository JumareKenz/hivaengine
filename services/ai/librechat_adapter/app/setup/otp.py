"""Email verification for the self-service setup flow. A 6-digit OTP proves the caller owns
the email before any org/API-key gets minted with the admin-level secrets in app/config.py —
in-process (single container, no new infra) since a 10-minute TTL doesn't need to survive a
restart. Verified emails get a signed, stateless `setup_token` (HMAC over email+expiry) so the
account/connection endpoints don't need their own session store either."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time

import httpx

from app.config import settings

logger = logging.getLogger("hiva.setup.otp")

_OTP_TTL_SECONDS = 600
_SETUP_TOKEN_TTL_SECONDS = 3600
_otp_store: dict[str, tuple[str, float]] = {}


class InvalidOtp(Exception):
    pass


class InvalidSetupToken(Exception):
    pass


def generate_and_store_otp(email: str) -> str:
    code = f"{secrets.randbelow(1_000_000):06d}"
    _otp_store[email.lower()] = (code, time.time() + _OTP_TTL_SECONDS)
    logger.info("otp_generated email=%s", email)
    return code


def verify_otp(email: str, code: str) -> bool:
    entry = _otp_store.get(email.lower())
    if not entry:
        return False
    stored_code, expires_at = entry
    if time.time() > expires_at:
        del _otp_store[email.lower()]
        return False
    if not hmac.compare_digest(stored_code, code):
        return False
    del _otp_store[email.lower()]
    return True


def _sign(email: str, expires_at: int) -> str:
    secret = settings.SETUP_TOKEN_SECRET or "dev-only-insecure-setup-secret"
    msg = f"{email.lower()}:{expires_at}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def issue_setup_token(email: str) -> str:
    expires_at = int(time.time()) + _SETUP_TOKEN_TTL_SECONDS
    sig = _sign(email, expires_at)
    return f"{email.lower()}:{expires_at}:{sig}"


def resolve_setup_token(token: str) -> str:
    """Returns the verified email, or raises InvalidSetupToken."""
    try:
        email, expires_at_str, sig = token.split(":", 2)
        expires_at = int(expires_at_str)
    except (ValueError, AttributeError):
        raise InvalidSetupToken("Malformed setup token")

    if time.time() > expires_at:
        raise InvalidSetupToken("Setup token expired — verify your email again")
    if not hmac.compare_digest(_sign(email, expires_at), sig):
        raise InvalidSetupToken("Invalid setup token")
    return email


async def send_otp_email(email: str, code: str) -> bool:
    """Same degrade-to-logging posture as chatbot_platform's send_email(): never raises, and
    a missing RESEND_API_KEY just logs the code instead of failing the request (useful for
    local/dev runs without a real Resend account)."""
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not configured — OTP for %s is %s", email, code)
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
                json={
                    "from": settings.RESEND_FROM_EMAIL,
                    "to": [email],
                    "subject": "Your HIVA verification code",
                    "html": (
                        f"<p>Your HIVA verification code is:</p>"
                        f"<p style='font-size:28px;font-weight:600;letter-spacing:4px'>{code}</p>"
                        f"<p>This code expires in 10 minutes.</p>"
                    ),
                },
            )
        return resp.status_code < 300
    except Exception as exc:
        logger.warning("send_otp_email failed for %s: %s", email, exc)
        return False
