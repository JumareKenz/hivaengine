"""
Voice Service Configuration

Environment variables (all prefixed with VOICE_):
  VOICE_PORT                    Service port (default: 8500)
  VOICE_REDIS_URL               Redis connection string
  VOICE_JWT_PUBLIC_KEY_PATH     Path to RS256 public key
  VOICE_NLP_SERVICE_URL         URL to chatbot_platform for NLP
  VOICE_NLP_ENDPOINT            Chat endpoint prefix (default: /api/v1/chat)
  VOICE_CHATBOT_SLUG            Default chatbot slug (default: hiva-medichat)
  VOICE_GROQ_API_KEY            Groq Whisper API key (primary STT)
  VOICE_OPENAI_API_KEY          OpenAI Whisper API key (fallback STT)
  VOICE_ELEVENLABS_API_KEY      ElevenLabs TTS key (primary TTS for English)
  GOOGLE_APPLICATION_CREDENTIALS          Path to GCP service-account JSON
  GOOGLE_APPLICATION_CREDENTIALS_JSON     GCP service-account JSON (as string)
  VOICE_RATE_LIMIT_WS_PER_MINUTE  Max new WebSocket connections per user/minute
"""

import logging
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic_settings import BaseSettings

logger = logging.getLogger("hiva.voice.config")


class VoiceSettings(BaseSettings):
    """Voice service configuration with VOICE_ prefix."""

    # Service identity
    SERVICE_NAME: str = "hiva-voice"
    PORT: int = 8500
    HOST: str = "0.0.0.0"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    # CORS
    ALLOWED_ORIGINS: List[str] = [
        "https://hiva.chat",
        "https://api.hiva.chat",
        "http://localhost:3000",
        "http://localhost:5173",
    ]

    # Security
    JWT_PUBLIC_KEY_PATH: str = "/opt/hiva/keys/jwt-public.pem"
    JWT_ISSUER: str = "hiva-auth"
    JWT_ALGORITHM: str = "RS256"

    # Redis (sessions, rate limiting — DB 5)
    REDIS_URL: str = "redis://localhost:6379/5"
    REDIS_MAX_CONNECTIONS: int = 50
    SESSION_TIMEOUT_SECONDS: int = 300  # 5 minutes

    # VAD settings
    VAD_THRESHOLD: float = 0.5
    VAD_MIN_SILENCE_MS: int = 500
    VAD_SPEECH_PAD_MS: int = 100

    # Audio processing
    SAMPLE_RATE: int = 16000            # 16kHz for STT input
    CHUNK_DURATION_MS: int = 100
    MAX_AUDIO_BUFFER_SECONDS: int = 30

    # Bug-2 fix: was "http://admin_chat:8001" (wrong service) and "/api/v1/query" (wrong path).
    # chatbot_platform at :8400 owns the /api/v1/chat/{slug} endpoint.
    NLP_SERVICE_URL: str = "http://chatbot_platform:8400"
    NLP_ENDPOINT: str = "/api/v1/chat"      # complete endpoint = NLP_SERVICE_URL + NLP_ENDPOINT + "/" + slug
    NLP_TIMEOUT_SECONDS: int = 30

    # Default chatbot — overridable per WebSocket session via ?chatbot_slug=
    CHATBOT_SLUG: str = "hiva-medichat"

    # ── Cloud STT ──────────────────────────────────────────────────────────────
    OPENROUTER_API_KEY: str = ""    # primary  (openai/whisper-large-v3-turbo via OpenRouter)
    GROQ_API_KEY: str = ""          # secondary (whisper-large-v3-turbo, ~1-2s)
    OPENAI_API_KEY: str = ""        # fallback  (whisper-1, ~2-4s)

    # ── Cloud TTS ──────────────────────────────────────────────────────────────
    # ElevenLabs: primary for English (true streaming, ~200ms first chunk)
    ELEVENLABS_API_KEY: str = ""
    # Google Cloud TTS: primary for Nigerian languages (ha/yo/ig/pcm)
    # Auth via GOOGLE_APPLICATION_CREDENTIALS or GOOGLE_APPLICATION_CREDENTIALS_JSON
    # (not prefixed with VOICE_ — standard GCP env vars)

    # ── Feature flags ─────────────────────────────────────────────────────────
    ENABLED: bool = False           # VOICE_ENABLED — gates /api/voice/process
    TEST_UI_ENABLED: bool = True    # VOICE_TEST_UI_ENABLED — gates /api/voice/test

    # ── Rate limiting ──────────────────────────────────────────────────────────
    RATE_LIMIT_WS_PER_MINUTE: int = 10  # new WebSocket connections per user per minute

    # Monitoring
    METRICS_PORT: int = 8501
    PROMETHEUS_MULTIPROC_DIR: str = "/tmp/prometheus"

    class Config:
        env_prefix = "VOICE_"
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "allow"


@lru_cache()
def get_settings() -> VoiceSettings:
    """Get cached settings instance."""
    settings = VoiceSettings()

    if not Path(settings.JWT_PUBLIC_KEY_PATH).exists():
        logger.warning(
            "JWT public key not found at %s — JWT validation will fail.",
            settings.JWT_PUBLIC_KEY_PATH,
        )

    # Warn if no STT keys configured (service won't transcribe)
    if not settings.GROQ_API_KEY and not settings.OPENAI_API_KEY:
        logger.warning(
            "No cloud STT key configured (VOICE_GROQ_API_KEY / VOICE_OPENAI_API_KEY). "
            "Transcription will fail."
        )

    # Warn if no TTS keys configured (service will fall back to gTTS)
    if not settings.ELEVENLABS_API_KEY:
        logger.warning(
            "VOICE_ELEVENLABS_API_KEY not set — English TTS will use gTTS (lower quality)."
        )

    return settings
