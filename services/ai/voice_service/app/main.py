"""
HIVA Voice Service — Main FastAPI Application

Cloud-only mode: no local model files or binaries required.
STT: Groq Whisper (primary) / OpenAI Whisper (fallback)
TTS: ElevenLabs streaming (English) / Google Cloud TTS (Nigerian languages) / gTTS (fallback)

Service Port:  8500
WebSocket:     wss://api.hiva.chat/voice/stream?token=<JWT>[&chatbot_slug=hiva-medichat]
HTTP (one-shot): POST /api/voice/process
Health:        GET  /voice/health
"""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import voice, voice_process
from app.core.config import get_settings
from app.core.events import lifespan
from app.utils.logging import setup_logging


def create_app() -> FastAPI:
    """Application factory."""
    settings = get_settings()

    setup_logging(level=settings.LOG_LEVEL, json_format=not settings.DEBUG)
    logger = logging.getLogger("hiva.voice.main")

    logger.info("Creating %s (cloud-only mode)…", settings.SERVICE_NAME)

    app = FastAPI(
        title="HIVA Voice Service",
        description="""
Real-time voice interaction service for the HIVA healthcare platform.

## Endpoints

| Endpoint | Protocol | Description |
|---|---|---|
| `/voice/stream` | WSS | Push-to-talk streaming (primary) |
| `/api/voice/process` | HTTPS POST | One-shot audio or text → speech |
| `/voice/health` | HTTPS GET | Cloud provider status |
| `/voice/metrics` | HTTPS GET | Prometheus metrics |

## WebSocket Protocol

Connect: `wss://api.hiva.chat/voice/stream?token=<JWT>&chatbot_slug=hiva-medichat`

**Client → Server**
- Binary frames: 16kHz 16-bit mono PCM (~100ms chunks)
- `{"type": "ping"}` · `{"type": "start_listening"}` · `{"type": "stop_listening"}`
- `{"type": "barge_in"}` or `{"type": "cancel"}` — interrupt current TTS

**Server → Client**
- `{"type": "speech_started"}` — VAD detected voice
- `{"type": "transcript", "text": "...", "is_final": true}`
- `{"type": "response_text", "text": "...", "source": "...", "confidence": 0.9}`
- Binary frames: PCM 22050 Hz 16-bit (ElevenLabs/Google) or MP3 (gTTS fallback)
- `{"type": "audio_complete"}` — TTS stream finished
- `{"type": "barge_in_accepted"}` — mid-speech interrupt acknowledged
- `{"type": "error", "message": "..."}`

## Routing

`chatbot_slug` selects the NLP backend:
- `hiva-medichat` — general health assistant (default)
- `clinical-pph` — clinical PPH decision support
- `admin-chat` — NL-to-SQL analytics

## Privacy (NDPR)
Audio is processed transiently in memory; nothing is persisted.
Session transcripts are stored in Redis with a 24-hour TTL.
        """,
        version="2.0.0",
        docs_url="/docs" if settings.DEBUG else None,
        redoc_url="/redoc" if settings.DEBUG else None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(voice.router, prefix="/voice", tags=["voice"])
    app.include_router(voice_process.router, prefix="/api/voice", tags=["voice-http"])

    @app.get("/")
    async def root():
        return {
            "service":            settings.SERVICE_NAME,
            "version":            "2.0.0",
            "mode":               "cloud",
            "status":             "running",
            "port":               settings.PORT,
            "websocket_endpoint": "/voice/stream",
            "http_endpoint":      "/api/voice/process",
            "health_endpoint":    "/voice/health",
            "features": [
                "push_to_talk",
                "barge_in",
                "streaming_stt",
                "streaming_tts",
                "multi_turn",
                "multi_language",
                "configurable_slug",
            ],
        }

    logger.info("Application created successfully")
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        log_level=settings.LOG_LEVEL.lower(),
        workers=1 if settings.DEBUG else None,
    )
