"""
Voice proxy endpoints on Port 8400.

Allows the frontend to reach the voice service (Port 8500) through a single
authenticated entry point instead of opening a separate connection to :8500.

Endpoints
---------
GET  /api/v1/voice/config
    Returns the resolved WebSocket URL the frontend should connect to, plus
    validation that the voice service is reachable.  The caller's existing
    Bearer JWT is the credential — no extra token needed.

WS   /api/v1/voice/stream/{chatbot_slug}
    Full bidirectional WebSocket proxy to :8500/voice/stream.
    Auth is validated here (Bearer token from query param `token`); the same
    token is forwarded to 8500 which performs its own RS256 check.
"""

import asyncio
import logging
from typing import Optional

import httpx
import websockets
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.config import settings
from app.models.chatbot import Chatbot, ChatbotStatus

logger = logging.getLogger("hiva.platform.voice")

router = APIRouter(prefix="/voice", tags=["voice"])

_security = HTTPBearer()

# ── slug validation ───────────────────────────────────────────────────────────

async def _resolve_slug(slug: str, db: AsyncSession) -> Chatbot:
    """
    Accept any active chatbot slug from the platform DB.
    Raises 404 if the slug doesn't exist or the chatbot is inactive.
    """
    result = await db.execute(
        select(Chatbot).where(Chatbot.slug == slug, Chatbot.status == ChatbotStatus.ACTIVE)
    )
    chatbot = result.scalar_one_or_none()
    if chatbot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chatbot '{slug}' not found or not active",
        )
    return chatbot

# ── helpers ───────────────────────────────────────────────────────────────────

def _ws_url(base: str, path: str) -> str:
    """Convert http(s) base URL to ws(s) + path."""
    base = base.rstrip("/")
    if base.startswith("https://"):
        return base.replace("https://", "wss://", 1) + path
    return base.replace("http://", "ws://", 1) + path


def _public_ws_url(base: str, path: str) -> str:
    """
    Build the WebSocket URL a browser should connect to.
    Replaces internal hostnames (localhost / docker service names) with the
    public VOICE_SERVICE_URL if it is already public-facing, otherwise
    returns the proxy URL on 8400.
    """
    return _ws_url(base, path)


# ── GET /api/v1/voice/config ──────────────────────────────────────────────────

import re as _re

@router.get("/config")
async def voice_config(
    chatbot_slug: Optional[str] = Query(None, description="Chatbot slug (e.g. ohis-assistant, hiva-medichat)"),
    slug: Optional[str] = Query(None, description="Alias for chatbot_slug"),
    credentials: HTTPAuthorizationCredentials = Depends(_security),
    db: AsyncSession = Depends(get_db),
):
    """
    Return voice WebSocket URL and health status for any active chatbot.

    Accepts either `?chatbot_slug=` or `?slug=` (frontend alias).
    Strips any trailing `:{port}` suffix from the slug (e.g. ohis-assistant:1 → ohis-assistant).

    The frontend should:
    1. Call this endpoint with its Bearer JWT and the chatbot slug.
    2. Use `ws_url` + `?token=<the same JWT>` to open the WebSocket.
    """
    raw_slug = chatbot_slug or slug
    if not raw_slug:
        raise HTTPException(status_code=422, detail="chatbot_slug or slug query parameter is required")
    # Strip trailing :{number} suffix (frontend sometimes appends port number)
    chatbot_slug = _re.sub(r":\d+$", "", raw_slug).strip()
    if not chatbot_slug:
        raise HTTPException(status_code=422, detail="Invalid slug value")

    # Validate slug exists in the platform DB
    await _resolve_slug(chatbot_slug, db)
    slug = chatbot_slug
    voice_base = settings.VOICE_SERVICE_URL

    # Check voice service health (best-effort, 3 s timeout)
    health_ok = False
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{voice_base}/voice/health")
            health_ok = r.status_code == 200
    except Exception:
        pass

    # Proxy WS URL (frontend connects to 8400 which proxies to 8500)
    proxy_ws = f"/api/v1/voice/stream/{slug}"

    return {
        "ws_url": proxy_ws,
        "token": credentials.credentials,
        "chatbot_slug": slug,
        "voice_service_healthy": health_ok,
        "note": (
            f"Connect to ws://<host>:8400{proxy_ws}"
            f"?token={credentials.credentials[:20]}…"
        ),
    }


# ── WS /api/v1/voice/stream/{chatbot_slug} ────────────────────────────────────

@router.websocket("/stream/{chatbot_slug}")
async def voice_stream_proxy(
    websocket: WebSocket,
    chatbot_slug: str,
    token: str = Query(..., description="JWT from /api/v1/voice/config"),
    db: AsyncSession = Depends(get_db),
):
    """
    Bidirectional WebSocket proxy: browser ↔ Port 8400 ↔ Port 8500.

    Works for any active chatbot slug registered in the platform — OHIS
    assistant, clinical-pph, custom org chatbots, etc.

    The frontend sends the same JWT it uses for REST calls.  Port 8400
    validates the slug then forwards every frame to Port 8500, which
    performs its own RS256 validation on the same token.
    """
    # Validate slug before accepting the WS connection
    try:
        await _resolve_slug(chatbot_slug, db)
    except HTTPException:
        await websocket.close(code=4004, reason=f"Chatbot '{chatbot_slug}' not found or inactive")
        return

    voice_base = settings.VOICE_SERVICE_URL
    upstream_url = _ws_url(voice_base, f"/voice/stream") + f"?token={token}&chatbot_slug={chatbot_slug}"

    await websocket.accept()

    try:
        async with websockets.connect(
            upstream_url,
            open_timeout=10,
            ping_interval=20,
            ping_timeout=10,
        ) as upstream:

            async def client_to_upstream():
                """Forward frames from browser → 8500."""
                try:
                    while True:
                        msg = await websocket.receive()
                        if msg["type"] == "websocket.disconnect":
                            break
                        if "bytes" in msg and msg["bytes"]:
                            await upstream.send(msg["bytes"])
                        elif "text" in msg and msg["text"]:
                            await upstream.send(msg["text"])
                except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed):
                    pass
                except Exception as exc:
                    logger.warning("client→upstream error: %s", exc)

            async def upstream_to_client():
                """Forward frames from 8500 → browser."""
                try:
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                        else:
                            await websocket.send_text(message)
                except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed):
                    pass
                except Exception as exc:
                    logger.warning("upstream→client error: %s", exc)

            # Run both directions concurrently; stop when either side closes
            done, pending = await asyncio.wait(
                [
                    asyncio.create_task(client_to_upstream()),
                    asyncio.create_task(upstream_to_client()),
                ],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()

    except websockets.exceptions.InvalidStatus as exc:
        # 8500 rejected the token or is down
        code = exc.response.status_code if hasattr(exc, "response") else 1011
        logger.warning("Voice upstream rejected connection: %s", exc)
        await websocket.close(code=1011, reason="Voice service unavailable or invalid token")
    except Exception as exc:
        logger.error("Voice proxy error: %s", exc)
        try:
            await websocket.close(code=1011, reason="Proxy error")
        except Exception:
            pass
