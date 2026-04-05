"""
Application lifecycle events for Voice Service — cloud-only mode.

Startup: validate cloud API keys, connect Redis, init Prometheus.
Shutdown: close Redis.

Local model file and binary checks (whisper.cpp / Piper) have been removed.
"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI

from app.core.config import get_settings

logger = logging.getLogger("hiva.voice.events")


class AppState:
    redis_pool: Optional[object] = None


_state = AppState()


def get_app_state() -> AppState:
    return _state


def _check_cloud_keys() -> list[str]:
    """Warn about missing cloud API keys.  Returns list of warnings (not fatal)."""
    settings = get_settings()
    warnings = []

    stt_ok = bool(
        os.getenv("VOICE_GROQ_API_KEY") or os.getenv("GROQ_API_KEY") or settings.GROQ_API_KEY
        or os.getenv("VOICE_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or settings.OPENAI_API_KEY
    )
    if not stt_ok:
        warnings.append("No cloud STT key (VOICE_GROQ_API_KEY / VOICE_OPENAI_API_KEY) — transcription will fail")

    el_ok = bool(
        os.getenv("VOICE_ELEVENLABS_API_KEY") or os.getenv("ELEVENLABS_API_KEY")
        or getattr(settings, "ELEVENLABS_API_KEY", "")
    )
    google_ok = bool(
        os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    )
    if not el_ok and not google_ok:
        warnings.append("No TTS key (VOICE_ELEVENLABS_API_KEY / GOOGLE_APPLICATION_CREDENTIALS) — will use gTTS fallback")
    elif not google_ok:
        warnings.append("No GOOGLE_APPLICATION_CREDENTIALS — Nigerian language TTS (ha/yo/ig) will use gTTS fallback")

    return warnings


async def _init_redis() -> Optional[object]:
    settings = get_settings()
    try:
        import redis.asyncio as aioredis
        pool = aioredis.from_url(
            settings.REDIS_URL,
            max_connections=settings.REDIS_MAX_CONNECTIONS,
            decode_responses=True,
        )
        await pool.ping()
        logger.info("Redis connected: %s", settings.REDIS_URL)
        return pool
    except Exception as exc:
        logger.warning("Redis unavailable (%s) — sessions/rate-limiting disabled", exc)
        return None


async def _init_prometheus():
    settings = get_settings()
    prom_dir = Path(settings.PROMETHEUS_MULTIPROC_DIR)
    prom_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = str(prom_dir)
    logger.info("Prometheus multiprocess dir: %s", prom_dir)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan — startup then shutdown."""
    settings = get_settings()
    logger.info("Starting %s v2.0.0 (cloud-only)…", settings.SERVICE_NAME)
    logger.info("port=%d  debug=%s", settings.PORT, settings.DEBUG)

    # Cloud key checks
    warnings = _check_cloud_keys()
    for w in warnings:
        logger.warning("  ! %s", w)
    if not warnings:
        logger.info("Cloud API keys: all configured")

    # Redis
    _state.redis_pool = await _init_redis()

    # Prometheus
    await _init_prometheus()

    logger.info("Voice Service ready — ws://0.0.0.0:%d/voice/stream", settings.PORT)

    yield

    # Shutdown
    logger.info("Shutting down…")
    if _state.redis_pool:
        await _state.redis_pool.close()
    logger.info("Shutdown complete")
