"""
Voice API Routes

WebSocket endpoint for real-time voice streaming plus health / metrics.

Changes:
  Bug-5 fix: `Response` was imported at line 291 after its use in metrics().
             It is now imported at the top with the other FastAPI symbols.
  Rate limiting: per-user sliding-window check (Redis) before accept().
  Histogram buckets: extended to 30s to cover long NLP queries.
  Health: refuses connections with 503 if no STT or TTS API key is configured.
  Configurable slug: chatbot_slug query param forwarded to VoiceSession.
  Barge-in: documented in protocol docstring.
"""

import asyncio
import logging
import os
import time
from typing import Optional

import httpx

from fastapi import (
    APIRouter, Depends, HTTPException, Query,
    Response,           # Bug-5 fix: moved from bottom of file to here
    WebSocket, WebSocketException, status,
)
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Histogram, Info, generate_latest, CONTENT_TYPE_LATEST

from app.core.config import get_settings
from app.core.security import VoiceUser, validate_websocket_token
from app.models.schemas import HealthCheckResponse, SessionInfoResponse
from app.services.voice_session import (
    VoiceSessionManager, check_rate_limit, get_session_manager,
)

logger = logging.getLogger("hiva.voice.api")

router = APIRouter()

# ── Prometheus metrics ────────────────────────────────────────────────────────

METRIC_INFO = Info("hiva_voice_service", "Voice service information")
METRIC_SESSIONS_TOTAL = Counter(
    "hiva_voice_sessions_total",
    "Total voice sessions",
    ["status"],
)
METRIC_AUDIO_DURATION = Histogram(
    "hiva_voice_audio_duration_seconds",
    "Duration of received audio",
    buckets=[0.5, 1, 5, 10, 30, 60, 120],   # extended to 120s
)
METRIC_PIPELINE_LATENCY = Histogram(
    "hiva_voice_pipeline_latency_seconds",
    "STT+NLP+TTS pipeline latency",
    # Extended to 30s to capture slow NLP/TTS outliers
    buckets=[0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0],
)

METRIC_INFO.info({"version": "2.0.0", "service": "hiva-voice", "mode": "cloud"})


# ── Cloud-readiness guard ─────────────────────────────────────────────────────

def _stt_configured() -> bool:
    """True if at least one cloud STT key is present."""
    settings = get_settings()
    return bool(
        os.getenv("VOICE_GROQ_API_KEY") or os.getenv("GROQ_API_KEY") or settings.GROQ_API_KEY
        or os.getenv("VOICE_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or settings.OPENAI_API_KEY
    )


def _tts_configured() -> bool:
    """True if at least one cloud TTS credential is present."""
    settings = get_settings()
    return bool(
        os.getenv("VOICE_ELEVENLABS_API_KEY") or os.getenv("ELEVENLABS_API_KEY")
        or getattr(settings, "ELEVENLABS_API_KEY", "")
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    )


# ── WebSocket endpoint ────────────────────────────────────────────────────────

@router.websocket("/stream")
async def voice_stream(
    websocket: WebSocket,
    token: str = Query(..., description="JWT authentication token"),
    chatbot_slug: Optional[str] = Query(
        None,
        description=(
            "Chatbot slug to route this session to "
            "(e.g. hiva-medichat, clinical-pph). "
            "Defaults to the value of VOICE_CHATBOT_SLUG."
        ),
    ),
    session_manager: VoiceSessionManager = Depends(get_session_manager),
):
    """
    WebSocket endpoint for real-time push-to-talk voice interaction.

    **Authentication:** JWT (RS256) passed as `?token=<JWT>`.

    **Routing:** `?chatbot_slug=<slug>` selects which HIVA service handles NLP.
    Supported values: `hiva-medichat` (default), `clinical-pph`, `admin-chat`.

    **Client → Server messages:**
    - Binary frames: 16kHz 16-bit mono PCM audio chunks (~100ms recommended)
    - `{"type": "ping"}`                   — keepalive
    - `{"type": "start_listening"}`        — reset VAD and begin new utterance
    - `{"type": "stop_listening"}`         — force end of speech
    - `{"type": "cancel"}` or `{"type": "barge_in"}` — cancel current TTS

    **Server → Client messages:**
    - `{"type": "speech_started"}`                       — VAD detected speech
    - `{"type": "transcript", "text": "...", "is_final": true}`
    - `{"type": "response_text", "text": "...", "source": "...", "confidence": 0.9}`
    - Binary frames: raw PCM (22050 Hz 16-bit) or MP3 (gTTS fallback)
    - `{"type": "audio_complete"}`
    - `{"type": "barge_in_accepted"}`                    — barge-in acknowledged
    - `{"type": "error", "message": "..."}`

    **Refusal conditions (no `accept()` call):**
    - Invalid / expired JWT → 1008
    - Rate limit exceeded   → 1008
    - No STT/TTS keys configured → 1011 (service not ready)
    """
    settings = get_settings()

    # Refuse if cloud APIs are not configured (Bug-4 related: health must reflect reality)
    if not _stt_configured() or not _tts_configured():
        await websocket.close(
            code=1011,
            reason="Voice service not ready: cloud API keys not configured",
        )
        return

    # JWT validation
    try:
        user: VoiceUser = validate_websocket_token(token)
    except WebSocketException:
        await websocket.close(code=1008, reason="Invalid token")
        return

    # Per-user rate limiting (sliding window, Redis)
    if not await check_rate_limit(
        session_manager.redis,
        user.user_id,
        settings.RATE_LIMIT_WS_PER_MINUTE,
    ):
        logger.warning("Rate limit exceeded for user %s", user.user_id)
        await websocket.close(code=1008, reason="Rate limit exceeded")
        return

    await websocket.accept()
    logger.info("WebSocket accepted: user=%s slug=%s", user.user_id, chatbot_slug)

    session = await session_manager.create_session(
        websocket, user, chatbot_slug=chatbot_slug
    )

    try:
        METRIC_SESSIONS_TOTAL.labels(status="started").inc()
        await session.initialize()
        await session.run()
        METRIC_SESSIONS_TOTAL.labels(status="completed").inc()
    except Exception as exc:
        logger.error("Session error: %s", exc, exc_info=True)
        METRIC_SESSIONS_TOTAL.labels(status="error").inc()
    finally:
        await session.close()
        await session_manager.remove_session(session.session_id)


# ── Health endpoint ───────────────────────────────────────────────────────────

@router.get("/health", response_model=HealthCheckResponse)
async def health_check(
    session_manager: VoiceSessionManager = Depends(get_session_manager),
):
    """
    Health check endpoint.

    Returns 503 (in the body status field) if critical cloud APIs are not
    configured.  The HTTP status code is always 200 so load-balancers can
    read the JSON body.

    Perform lightweight reachability probes against Groq, ElevenLabs, and
    Google Cloud TTS.  Probe failures are reported in the response but do NOT
    affect the top-level status unless all providers for a category fail.
    """
    settings = get_settings()
    services: dict = {}

    # Core service status
    stt_ready = _stt_configured()
    tts_ready = _tts_configured()
    services["stt"] = "ready" if stt_ready else "not_configured"
    services["tts"] = "ready" if tts_ready else "not_configured"

    # Redis
    redis_status = "disconnected"
    if session_manager.redis:
        try:
            await session_manager.redis.ping()
            redis_status = "connected"
        except Exception:
            pass
    services["redis"] = redis_status

    # NLP bridge
    services["nlp_bridge"] = "connected" if session_manager._nlp_bridge else "disconnected"

    # ── Provider probes ───────────────────────────────────────────────────────
    providers: dict = {}

    # Groq Whisper probe
    t0 = time.monotonic()
    groq_key = (
        os.getenv("VOICE_GROQ_API_KEY", "") or os.getenv("GROQ_API_KEY", "")
        or settings.GROQ_API_KEY
    )
    if groq_key:
        try:
            async with httpx.AsyncClient(timeout=3.0) as c:
                r = await c.get(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {groq_key}"},
                )
            groq_ok, groq_detail = r.status_code < 500, f"HTTP {r.status_code}"
        except Exception as exc:
            groq_ok, groq_detail = False, str(exc)
    else:
        groq_ok, groq_detail = False, "no api key"
    providers["groq_stt"] = {
        "ok": groq_ok,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": groq_detail,
    }

    # OpenAI Whisper probe (only if Groq absent)
    if not groq_key:
        t0 = time.monotonic()
        oai_key = (
            os.getenv("VOICE_OPENAI_API_KEY", "") or os.getenv("OPENAI_API_KEY", "")
            or settings.OPENAI_API_KEY
        )
        if oai_key:
            try:
                async with httpx.AsyncClient(timeout=3.0) as c:
                    r = await c.get(
                        "https://api.openai.com/v1/models",
                        headers={"Authorization": f"Bearer {oai_key}"},
                    )
                oai_ok, oai_detail = r.status_code < 500, f"HTTP {r.status_code}"
            except Exception as exc:
                oai_ok, oai_detail = False, str(exc)
        else:
            oai_ok, oai_detail = False, "no api key"
        providers["openai_stt"] = {
            "ok": oai_ok,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "detail": oai_detail,
        }

    # ElevenLabs probe
    t0 = time.monotonic()
    el_key = (
        os.getenv("VOICE_ELEVENLABS_API_KEY", "") or os.getenv("ELEVENLABS_API_KEY", "")
        or getattr(settings, "ELEVENLABS_API_KEY", "")
    )
    if el_key:
        try:
            # Test actual synthesis permission (the only permission voice service needs)
            async with httpx.AsyncClient(timeout=10.0) as c:
                r = await c.post(
                    "https://api.elevenlabs.io/v1/text-to-speech/cgSgspJ2msm6clMCkdW9/stream",
                    headers={"xi-api-key": el_key, "Content-Type": "application/json"},
                    json={
                        "text": "Hi.",
                        "model_id": "eleven_turbo_v2_5",
                        "output_format": "pcm_22050",
                        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
                    },
                )
            el_ok, el_detail = r.status_code == 200, f"HTTP {r.status_code}"
        except Exception as exc:
            el_ok, el_detail = False, str(exc)
    else:
        el_ok, el_detail = False, "no api key"
    providers["elevenlabs_tts"] = {
        "ok": el_ok,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": el_detail,
    }

    # Google Cloud TTS probe
    t0 = time.monotonic()
    has_google = bool(
        os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    )
    google_ok, google_detail = False, "no credentials"
    if has_google:
        try:
            from app.services.tts_service import _google_access_token
            loop = asyncio.get_running_loop()
            token = await loop.run_in_executor(None, _google_access_token)
            google_ok     = token is not None
            google_detail = "credentials valid" if google_ok else "auth failed"
        except Exception as exc:
            google_detail = str(exc)
    providers["google_tts"] = {
        "ok": google_ok,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": google_detail,
    }

    # ── Determine overall status ──────────────────────────────────────────────
    # Mark unhealthy (but still return 200) if critical providers are absent
    if not stt_ready or not tts_ready:
        overall = "not_ready"
    elif not (groq_ok or providers.get("openai_stt", {}).get("ok")):
        overall = "degraded"   # STT keys set but can't reach provider
    elif not (el_ok or google_ok):
        overall = "degraded"   # TTS keys set but can't reach any provider
    else:
        overall = "healthy"

    return HealthCheckResponse(
        status=overall,
        version="2.0.0",
        timestamp=time.time(),
        services=services,
        metrics={
            "active_sessions": session_manager.get_active_count(),
            "providers": providers,
            "cloud_mode": True,
        },
    )


# ── Metrics endpoint ──────────────────────────────────────────────────────────

@router.get("/metrics")
async def metrics():
    """Prometheus metrics endpoint."""
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )


# ── Session management endpoints ──────────────────────────────────────────────

@router.get("/session/{session_id}", response_model=SessionInfoResponse)
async def get_session_info(
    session_id: str,
    session_manager: VoiceSessionManager = Depends(get_session_manager),
):
    """Get information about an active session."""
    session = session_manager.sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    return SessionInfoResponse(
        session_id=session.session_id,
        user_id=session.user.user_id,
        org_id=session.user.org_id,
        state=session.state.value,
        connected_at=session.metrics.connected_at,
        duration_seconds=session.metrics.duration_seconds,
        metrics={
            "audio_chunks": session.metrics.audio_chunks_received,
            "utterances":   session.metrics.utterances_processed,
            "errors":       session.metrics.errors,
        },
    )


@router.post("/sessions/{session_id}/close")
async def close_session(
    session_id: str,
    session_manager: VoiceSessionManager = Depends(get_session_manager),
):
    """Force-close a session (admin)."""
    session = session_manager.sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    await session.close()
    await session_manager.remove_session(session_id)
    return {"status": "closed", "session_id": session_id}
