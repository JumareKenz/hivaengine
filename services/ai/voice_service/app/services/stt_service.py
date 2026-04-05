"""
Speech-to-Text service — cloud-only.

All whisper.cpp subprocess code has been removed.  No local model files or
binaries are required on the host.

Provider chain:
  1. Groq Whisper API  (VOICE_GROQ_API_KEY or GROQ_API_KEY)  — ~1-2s latency
  2. OpenAI Whisper API (VOICE_OPENAI_API_KEY or OPENAI_API_KEY) — ~2-4s latency

If neither key is present the service raises RuntimeError so the health
endpoint can report 503 before any connection is accepted.

Privacy: audio bytes travel over TLS to the provider for the duration of the
call; nothing is persisted locally beyond the in-flight request.
"""

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

import httpx
import numpy as np

from app.core.config import get_settings
from app.utils.audio import convert_to_wav

logger = logging.getLogger("hiva.voice.stt")


@dataclass
class STTResult:
    """STT transcription result."""
    text: str
    language: str = "en"
    confidence: float = 0.0
    duration_ms: int = 0
    processing_ms: int = 0
    is_partial: bool = False


# Language names returned by Whisper APIs → ISO 639-1 codes
_LANG_NAME_MAP: dict[str, str] = {
    "english": "en", "hausa": "ha", "yoruba": "yo", "igbo": "ig",
    "pidgin": "pcm", "nigerian pidgin": "pcm",
    "french": "fr", "arabic": "ar", "swahili": "sw", "portuguese": "pt",
    "german": "de", "spanish": "es",
}


def _normalise_lang(raw: str) -> str:
    """Convert Whisper language name or code to a 2-letter ISO code."""
    if not raw:
        return "en"
    lower = raw.lower().strip()
    if lower in _LANG_NAME_MAP:
        return _LANG_NAME_MAP[lower]
    return lower[:2] if len(lower) >= 2 else "en"


class CloudSTTService:
    """
    Cloud-based STT using Groq Whisper (primary) and OpenAI Whisper (fallback).

    Drop-in replacement for the former WhisperSTTService.  Exposes the same
    public methods: ``transcribe()`` and ``transcribe_numpy()``.
    """

    _GROQ_BASE  = "https://api.groq.com/openai/v1"
    _GROQ_MODEL = "whisper-large-v3-turbo"
    _OAI_BASE   = "https://api.openai.com/v1"
    _OAI_MODEL  = "whisper-1"

    # Shared httpx limits
    _LIMITS  = httpx.Limits(max_connections=20, max_keepalive_connections=10)
    _TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)

    def __init__(self):
        self.settings = get_settings()
        self._semaphore = asyncio.Semaphore(6)  # max concurrent cloud STT calls

    # ── Key resolution ────────────────────────────────────────────────────────

    def _groq_key(self) -> str:
        return (
            os.getenv("VOICE_GROQ_API_KEY", "")
            or os.getenv("GROQ_API_KEY", "")
            or self.settings.GROQ_API_KEY
        )

    def _openai_key(self) -> str:
        return (
            os.getenv("VOICE_OPENAI_API_KEY", "")
            or os.getenv("OPENAI_API_KEY", "")
            or self.settings.OPENAI_API_KEY
        )

    # ── Public API ────────────────────────────────────────────────────────────

    async def transcribe(
        self,
        audio_data: bytes,
        sample_rate: int = 16000,
        language: Optional[str] = None,
        task: str = "transcribe",
    ) -> STTResult:
        """
        Transcribe raw PCM (or WAV) audio via cloud API.

        Args:
            audio_data: 16-bit mono PCM bytes, or already-wrapped WAV
            sample_rate: Used when wrapping raw PCM in WAV
            language: ISO 639-1 hint; None = auto-detect
            task: 'transcribe' or 'translate'
        """
        start = time.monotonic()

        # Wrap in WAV container if the caller sent raw PCM
        if audio_data[:4] != b"RIFF":
            wav_data = convert_to_wav(audio_data, sample_rate=sample_rate)
        else:
            wav_data = audio_data

        async with self._semaphore:
            return await self._transcribe_with_fallback(wav_data, language, task, start)

    async def transcribe_numpy(
        self,
        audio_array: np.ndarray,
        sample_rate: int = 16000,
        language: Optional[str] = None,
    ) -> STTResult:
        """Transcribe from numpy array (int16 or float32)."""
        if audio_array.dtype == np.float32:
            audio_array = (audio_array * 32767).astype(np.int16)
        elif audio_array.dtype != np.int16:
            audio_array = audio_array.astype(np.int16)
        return await self.transcribe(audio_array.tobytes(), sample_rate, language)

    # ── Internal ──────────────────────────────────────────────────────────────

    async def _transcribe_with_fallback(
        self,
        wav_data: bytes,
        language: Optional[str],
        task: str,
        start: float,
    ) -> STTResult:
        """Try Groq; fall back to OpenAI; raise if both unavailable."""
        groq_key = self._groq_key()
        if groq_key:
            result = await self._call_whisper(
                wav_data, language, task, groq_key,
                self._GROQ_BASE, self._GROQ_MODEL, "Groq",
            )
            if result is not None:
                return STTResult(
                    text=result["text"],
                    language=result["language"],
                    duration_ms=result["duration_ms"],
                    processing_ms=int((time.monotonic() - start) * 1000),
                )

        openai_key = self._openai_key()
        if openai_key:
            result = await self._call_whisper(
                wav_data, language, task, openai_key,
                self._OAI_BASE, self._OAI_MODEL, "OpenAI",
            )
            if result is not None:
                return STTResult(
                    text=result["text"],
                    language=result["language"],
                    duration_ms=result["duration_ms"],
                    processing_ms=int((time.monotonic() - start) * 1000),
                )

        raise RuntimeError(
            "STT failed: no cloud API keys configured. "
            "Set VOICE_GROQ_API_KEY or VOICE_OPENAI_API_KEY."
        )

    @classmethod
    async def _call_whisper(
        cls,
        wav_data: bytes,
        language: Optional[str],
        task: str,
        api_key: str,
        base_url: str,
        model: str,
        provider: str,
    ) -> Optional[dict]:
        """
        POST to an OpenAI-compatible /audio/transcriptions endpoint.
        Returns parsed dict on success, None on any failure.
        """
        try:
            form: dict = {"model": model, "response_format": "verbose_json"}
            if language and language not in ("auto",):
                form["language"] = language
            if task == "translate":
                form["task"] = "translate"

            url = f"{base_url.rstrip('/')}/audio/transcriptions"
            async with httpx.AsyncClient(limits=cls._LIMITS, timeout=cls._TIMEOUT) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    files={"file": ("audio.wav", wav_data, "audio/wav")},
                    data=form,
                )
                resp.raise_for_status()
                data = resp.json()

            detected_lang = _normalise_lang(
                data.get("language") or language or "en"
            )
            return {
                "text": data.get("text", "").strip(),
                "language": detected_lang,
                "duration_ms": int(float(data.get("duration") or 0) * 1000),
            }

        except Exception as exc:
            logger.warning("%s Whisper failed: %s", provider, exc)
            return None

    async def probe(self) -> dict:
        """
        Light health check: verify the key reaches the provider.
        Returns {"ok": bool, "provider": str, "detail": str}.
        """
        groq_key = self._groq_key()
        if groq_key:
            try:
                async with httpx.AsyncClient(timeout=5.0) as c:
                    r = await c.get(
                        "https://api.groq.com/openai/v1/models",
                        headers={"Authorization": f"Bearer {groq_key}"},
                    )
                return {"ok": r.status_code < 500, "provider": "groq", "detail": f"HTTP {r.status_code}"}
            except Exception as e:
                return {"ok": False, "provider": "groq", "detail": str(e)}

        openai_key = self._openai_key()
        if openai_key:
            try:
                async with httpx.AsyncClient(timeout=5.0) as c:
                    r = await c.get(
                        "https://api.openai.com/v1/models",
                        headers={"Authorization": f"Bearer {openai_key}"},
                    )
                return {"ok": r.status_code < 500, "provider": "openai", "detail": f"HTTP {r.status_code}"}
            except Exception as e:
                return {"ok": False, "provider": "openai", "detail": str(e)}

        return {"ok": False, "provider": "none", "detail": "no api key configured"}


# ── Global singleton ──────────────────────────────────────────────────────────

_stt_service: Optional[CloudSTTService] = None


def get_stt_service() -> CloudSTTService:
    """Get or create the global CloudSTTService instance."""
    global _stt_service
    if _stt_service is None:
        _stt_service = CloudSTTService()
    return _stt_service


# Alias kept for any import that still references the old class name
WhisperSTTService = CloudSTTService
