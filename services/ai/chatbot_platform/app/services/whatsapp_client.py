"""
WhatsApp Cloud API client — sends messages via Meta Graph API v20.

Public API:
  send_text(phone_number_id, to, text, access_token) -> bool
  mark_read(phone_number_id, message_id, access_token) -> None
"""

import hashlib
import hmac
import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.facebook.com/v20.0"
_WA_TEXT_LIMIT = 4096

# Module-level async client — reused across requests for connection pooling.
# Lazily initialised so it is created inside the running event loop.
_http_client: Optional[httpx.AsyncClient] = None


def _client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=15.0)
    return _http_client


async def send_text(
    phone_number_id: str,
    to: str,
    text: str,
    access_token: str,
) -> bool:
    """
    Send a plain-text WhatsApp message.

    Truncates to 4 096 chars (Meta hard limit).
    Returns True on success, False on any error.
    """
    if not phone_number_id or not to or not access_token:
        logger.error("WhatsApp send_text: missing phone_number_id / to / access_token")
        return False

    if len(text) > _WA_TEXT_LIMIT:
        text = text[: _WA_TEXT_LIMIT - 1] + "…"

    url = f"{GRAPH_BASE}/{phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": text, "preview_url": False},
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    try:
        resp = await _client().post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            logger.error(
                "WhatsApp send_text failed [%s]: %s", resp.status_code, resp.text[:300]
            )
            return False
        return True
    except Exception as exc:
        logger.error("WhatsApp send_text exception: %s", exc)
        return False


async def mark_read(
    phone_number_id: str,
    message_id: str,
    access_token: str,
) -> None:
    """
    Mark an incoming message as read (shows double blue tick to sender).
    Best-effort — failures are logged but never raised.
    """
    if not phone_number_id or not message_id or not access_token:
        return

    url = f"{GRAPH_BASE}/{phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    try:
        await _client().post(url, json=payload, headers=headers)
    except Exception as exc:
        logger.debug("WhatsApp mark_read failed (non-critical): %s", exc)


async def react(
    phone_number_id: str,
    to: str,
    message_id: str,
    emoji: str,
    access_token: str,
) -> None:
    """
    React to a message with an emoji (best-effort).
    Pass emoji='' to remove an existing reaction.
    """
    if not phone_number_id or not to or not message_id or not access_token:
        return
    url = f"{GRAPH_BASE}/{phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "reaction",
        "reaction": {"message_id": message_id, "emoji": emoji},
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    try:
        await _client().post(url, json=payload, headers=headers)
    except Exception as exc:
        logger.debug("WhatsApp react failed (non-critical): %s", exc)


async def download_media(
    media_id: str,
    access_token: str,
) -> Optional[tuple[bytes, str]]:
    """
    Download a media attachment (voice note, image, etc.) from WhatsApp Cloud API.

    Meta returns a two-step flow:
      1. GET /{media_id}              → JSON with a short-lived pre-signed URL
      2. GET {presigned_url}          → raw media bytes (Authorization header required)

    Returns ``(bytes, mime_type)`` on success, ``None`` on any failure.
    """
    if not media_id or not access_token:
        logger.error("WhatsApp download_media: missing media_id or access_token")
        return None

    meta_url = f"{GRAPH_BASE}/{media_id}"
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        # Step 1 — get the presigned URL
        resp = await _client().get(meta_url, headers=headers)
        if resp.status_code != 200:
            logger.error(
                "WhatsApp download_media metadata failed [%s]: %s",
                resp.status_code, resp.text[:300],
            )
            return None

        meta = resp.json()
        download_url = meta.get("url")
        mime_type = meta.get("mime_type", "audio/ogg")
        if not download_url:
            logger.error("WhatsApp download_media: no 'url' field in metadata response")
            return None

        # Step 2 — fetch the bytes. 30s timeout covers slow mobile uploads.
        dl_resp = await _client().get(download_url, headers=headers, timeout=30.0)
        if dl_resp.status_code != 200:
            logger.error(
                "WhatsApp download_media fetch failed [%s]: %s",
                dl_resp.status_code, dl_resp.text[:300],
            )
            return None

        return dl_resp.content, mime_type

    except Exception as exc:
        logger.error("WhatsApp download_media exception: %s", exc)
        return None


def verify_signature(payload: bytes, signature_header: str, app_secret: str) -> bool:
    """
    Verify the X-Hub-Signature-256 header sent by Meta.

    Returns True when the computed HMAC matches the header value.
    Always returns True when app_secret is empty (disabled — dev mode).
    """
    if not app_secret:
        return True
    if not signature_header:
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode(), payload, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)
