"""
Text-to-Speech service — cloud-only.

All Piper subprocess code has been removed.  No local model files or
binaries are required on the host.

Language routing:
  English (en):              ElevenLabs streaming  →  gTTS fallback
  Nigerian (ha/yo/ig/pcm):   Google Cloud TTS       →  ElevenLabs multilingual  →  gTTS fallback

ElevenLabs uses a true server-side streaming endpoint: first PCM chunk arrives
in ~200-300ms, well under the 500ms target.

Google Cloud TTS has dedicated ha-NG / yo-NG / ig-NG voices and produces
intelligible pronunciation for Nigerian field workers.

gTTS (Google Translate TTS, free) is the last-resort fallback for any language;
it returns MP3 instead of PCM — clients should handle both formats.

Configured via:
  VOICE_ELEVENLABS_API_KEY or ELEVENLABS_API_KEY
  GOOGLE_APPLICATION_CREDENTIALS         — path to GCP service-account JSON
  GOOGLE_APPLICATION_CREDENTIALS_JSON    — GCP service-account JSON as a string
"""

import asyncio
import io
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import AsyncGenerator, Optional

import httpx

from app.core.config import get_settings

logger = logging.getLogger("hiva.voice.tts")

# ── ElevenLabs ────────────────────────────────────────────────────────────────
_EL_VOICE_EN    = "cgSgspJ2msm6clMCkdW9"   # Jessica — clear, professional (English)
_EL_VOICE_MULTI = "nPczCjzI2devNBz1zQrb"   # Rachel — eleven_multilingual_v2
_EL_MODEL_EN    = "eleven_turbo_v2_5"
_EL_MODEL_MULTI = "eleven_multilingual_v2"
_EL_API_BASE    = "https://api.elevenlabs.io/v1"
_EL_FMT_PCM     = "pcm_22050"              # raw 16-bit PCM @ 22050 Hz

# ── Google Cloud TTS ──────────────────────────────────────────────────────────
_GOOGLE_TTS_URL    = "https://texttospeech.googleapis.com/v1/text:synthesize"
_GOOGLE_SAMPLE_HZ  = 22050

# language code → (BCP-47 tag, voice name or None for automatic)
_GOOGLE_VOICES: dict[str, tuple[str, Optional[str]]] = {
    "ha":  ("ha-NG", None),                        # Hausa (Nigeria)
    "yo":  ("yo-NG", None),                        # Yoruba (Nigeria)
    "ig":  ("ig-NG", None),                        # Igbo (Nigeria)
    "pcm": ("en-NG", None),                        # Nigerian Pidgin → Nigerian English
    "en":  ("en-US", "en-US-Neural2-C"),           # High-quality Neural2 English
    "fr":  ("fr-FR", None),
    "ar":  ("ar-XA", None),
}

# ── gTTS lang map ─────────────────────────────────────────────────────────────
_GTTS_LANG: dict[str, str] = {
    "ha": "ha", "yo": "yo", "ig": "ig", "pcm": "en",
    "en": "en", "fr": "fr", "ar": "ar", "de": "de", "es": "es",
}


# ── TTSConfig / TTSResult (retained for API compatibility) ────────────────────

@dataclass
class TTSConfig:
    """TTS configuration (kept for interface compatibility)."""
    length_scale: float = 1.0
    noise_scale:  float = 0.667
    speaker_id:   Optional[int] = None
    sample_rate:  int = 22050


@dataclass
class TTSResult:
    """TTS synthesis result."""
    audio_data: bytes
    sample_rate: int
    duration_ms: int
    text: str


# ── Text helpers ──────────────────────────────────────────────────────────────

def _strip_markdown(text: str) -> str:
    """Remove basic markdown formatting unsuitable for speech."""
    text = re.sub(r'\*+([^*\n]+)\*+', r'\1', text)
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    text = re.sub(r'\n\s*[-*]\s+', '. ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'\s+\.', '.', text)
    text = re.sub(r'\.{2,}', '.', text)
    return text


def _split_sentences(text: str) -> list[str]:
    """
    Split text into sentence segments for incremental TTS synthesis.

    Short fragments (< 15 chars) are merged with their neighbours so we don't
    make API calls for single words or trailing punctuation.
    """
    parts = re.split(r'(?<=[.!?])\s+', text)
    merged: list[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if merged and len(part) < 15:
            merged[-1] += " " + part
        else:
            merged.append(part)
    return merged or [text]


# ── ElevenLabs streaming ──────────────────────────────────────────────────────

async def _el_stream(
    text: str,
    api_key: str,
    language: str = "en",
) -> AsyncGenerator[bytes, None]:
    """
    Stream raw PCM audio (22050 Hz, 16-bit) from ElevenLabs.

    Uses /stream endpoint so the first chunk arrives in ~200-300ms — well
    under the 500ms first-chunk target.  Returns an empty generator on any
    failure so callers can fall through to the next provider.
    """
    voice_id = _EL_VOICE_EN    if language == "en" else _EL_VOICE_MULTI
    model_id = _EL_MODEL_EN    if language == "en" else _EL_MODEL_MULTI

    url = f"{_EL_API_BASE}/text-to-speech/{voice_id}/stream"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
        ) as client:
            async with client.stream(
                "POST",
                url,
                headers={"xi-api-key": api_key, "Content-Type": "application/json"},
                json={
                    "text": text,
                    "model_id": model_id,
                    "output_format": _EL_FMT_PCM,
                    "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
                },
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    if chunk:
                        yield chunk
    except Exception as exc:
        logger.warning("ElevenLabs stream failed: %s", exc)
        return  # empty generator


# ── Google Cloud TTS ──────────────────────────────────────────────────────────

def _google_access_token() -> Optional[str]:
    """
    Obtain a Google Cloud bearer token (synchronous).

    Checks for an inline JSON credential string first, then falls back to the
    standard GOOGLE_APPLICATION_CREDENTIALS file path, then to ADC.
    Run this inside asyncio.get_running_loop().run_in_executor().
    """
    try:
        import google.auth  # type: ignore
        import google.auth.transport.requests  # type: ignore

        # Support inlined JSON for environments where file paths are awkward
        creds_json_str = os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", "")
        if creds_json_str:
            import tempfile
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
                f.write(creds_json_str)
                os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = f.name

        creds, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        creds.refresh(google.auth.transport.requests.Request())
        return creds.token
    except Exception as exc:
        logger.debug("Google Cloud auth failed: %s", exc)
        return None


async def _google_synth_sentence(text: str, language: str) -> Optional[bytes]:
    """
    Synthesise one sentence via Google Cloud TTS REST API.
    Returns raw LINEAR16 PCM bytes at _GOOGLE_SAMPLE_HZ, or None on failure.
    """
    import base64 as _b64

    loop = asyncio.get_running_loop()
    token = await loop.run_in_executor(None, _google_access_token)
    if token is None:
        return None

    lang_code, voice_name = _GOOGLE_VOICES.get(language, ("en-US", None))
    voice_cfg: dict = {"languageCode": lang_code}
    if voice_name:
        voice_cfg["name"] = voice_name

    payload = {
        "input": {"text": text},
        "voice": voice_cfg,
        "audioConfig": {
            "audioEncoding": "LINEAR16",
            "sampleRateHertz": _GOOGLE_SAMPLE_HZ,
        },
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                _GOOGLE_TTS_URL,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            audio_b64 = data.get("audioContent", "")
            if not audio_b64:
                return None

            raw = _b64.b64decode(audio_b64)
            # Strip WAV header if Google returns one
            if raw[:4] == b"RIFF":
                import wave
                with wave.open(io.BytesIO(raw)) as wf:
                    return wf.readframes(wf.getnframes())
            return raw

    except Exception as exc:
        logger.warning("Google Cloud TTS failed: %s", exc)
        return None


async def _google_tts_stream(text: str, language: str) -> AsyncGenerator[bytes, None]:
    """
    Stream audio from Google Cloud TTS, sentence by sentence.

    Each sentence is synthesised independently so the first audio chunk is
    emitted as soon as the first sentence is ready (~200-400ms).
    Falls back to gTTS on any sentence-level failure.
    """
    google_ok = True
    for sentence in _split_sentences(text):
        if not sentence.strip():
            continue

        if google_ok:
            pcm = await _google_synth_sentence(sentence, language)
            if pcm is not None:
                for i in range(0, len(pcm), 4096):
                    yield pcm[i:i + 4096]
                continue
            google_ok = False  # Mark failed; use gTTS for remaining sentences

        # gTTS fallback for this sentence
        mp3 = await _gtts_synth(sentence, language)
        for i in range(0, len(mp3), 4096):
            yield mp3[i:i + 4096]


# ── gTTS last resort ──────────────────────────────────────────────────────────

async def _gtts_synth(text: str, language: str) -> bytes:
    """Synthesise via gTTS (Google Translate TTS).  Returns MP3 bytes."""
    lang = _GTTS_LANG.get(language, "en")

    def _sync() -> bytes:
        from gtts import gTTS
        buf = io.BytesIO()
        gTTS(text=text, lang=lang, slow=False).write_to_fp(buf)
        return buf.getvalue()

    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, _sync), timeout=10.0
        )
    except Exception as exc:
        logger.error("gTTS failed: %s", exc)
        return b""


# ── CloudTTSService ───────────────────────────────────────────────────────────

class CloudTTSService:
    """
    Cloud TTS with automatic language routing and three-tier fallback chain.

    Drop-in replacement for the former PiperTTSService.

    English  →  ElevenLabs streaming  →  gTTS
    ha/yo/ig/pcm  →  Google Cloud TTS  →  ElevenLabs multilingual  →  gTTS
    """

    def __init__(self):
        self.settings = get_settings()

    def _el_key(self) -> str:
        return (
            os.getenv("VOICE_ELEVENLABS_API_KEY", "")
            or os.getenv("ELEVENLABS_API_KEY", "")
            or getattr(self.settings, "ELEVENLABS_API_KEY", "")
        )

    def _has_google_creds(self) -> bool:
        return bool(
            os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "")
            or os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", "")
        )

    async def synthesize_streaming(
        self,
        text: str,
        language: str = "en",
        chunk_duration_ms: int = 100,  # kept for signature compat; cloud streams own chunks
    ) -> AsyncGenerator[bytes, None]:
        """
        Yield raw PCM (or MP3 for gTTS fallback) audio chunks.

        ElevenLabs: yields 16-bit PCM @ 22050 Hz with first chunk in ~200ms.
        Google Cloud TTS: yields 16-bit PCM @ 22050 Hz sentence-by-sentence.
        gTTS: yields MP3 chunks; clients using WebAudio can decode these.
        """
        if not text.strip():
            return

        text = _strip_markdown(text)
        if len(text) > 2500:
            text = text[:2497] + "..."

        el_key = self._el_key()

        # ── English ────────────────────────────────────────────────────────
        if language == "en":
            if el_key:
                got = False
                async for chunk in _el_stream(text, el_key, language="en"):
                    got = True
                    yield chunk
                if got:
                    return
            # ElevenLabs unavailable/failed → gTTS
            async for chunk in _gtts_stream_bytes(text, language):
                yield chunk
            return

        # ── Nigerian languages ─────────────────────────────────────────────
        if language in ("ha", "yo", "ig", "pcm"):
            if self._has_google_creds():
                got = False
                async for chunk in _google_tts_stream(text, language):
                    got = True
                    yield chunk
                if got:
                    return

            # Google failed → try ElevenLabs multilingual
            if el_key:
                got = False
                async for chunk in _el_stream(text, el_key, language=language):
                    got = True
                    yield chunk
                if got:
                    return

            # Last resort → gTTS
            async for chunk in _gtts_stream_bytes(text, language):
                yield chunk
            return

        # ── Any other language ─────────────────────────────────────────────
        if el_key:
            got = False
            async for chunk in _el_stream(text, el_key, language=language):
                got = True
                yield chunk
            if got:
                return

        async for chunk in _gtts_stream_bytes(text, language):
            yield chunk

    async def synthesize(
        self,
        text: str,
        language: str = "en",
        config: Optional[TTSConfig] = None,
    ) -> TTSResult:
        """Synthesise to a single buffer (non-streaming use cases)."""
        start = time.monotonic()
        chunks: list[bytes] = []
        async for chunk in self.synthesize_streaming(text, language=language):
            chunks.append(chunk)
        audio_data = b"".join(chunks)
        duration_ms = int(len(audio_data) / (_GOOGLE_SAMPLE_HZ * 2) * 1000)
        return TTSResult(
            audio_data=audio_data,
            sample_rate=_GOOGLE_SAMPLE_HZ,
            duration_ms=duration_ms,
            text=text,
        )

    async def probe(self) -> dict:
        """
        Light health probe for ElevenLabs and Google Cloud TTS.
        Returns {"ok": bool, "elevenlabs": {...}, "google_tts": {...}}.
        """
        el_key = self._el_key()
        el_result: dict = {"ok": False, "detail": "no api key"}
        if el_key:
            try:
                # Synthesise a single word — the only permission the key needs is tts
                async with httpx.AsyncClient(timeout=10.0) as c:
                    r = await c.post(
                        f"{_EL_API_BASE}/text-to-speech/{_EL_VOICE_EN}/stream",
                        headers={"xi-api-key": el_key, "Content-Type": "application/json"},
                        json={
                            "text": "Hi.",
                            "model_id": _EL_MODEL_EN,
                            "output_format": _EL_FMT_PCM,
                            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
                        },
                    )
                el_result = {"ok": r.status_code == 200, "detail": f"HTTP {r.status_code}"}
            except Exception as exc:
                el_result = {"ok": False, "detail": str(exc)}

        google_result: dict = {"ok": False, "detail": "no credentials"}
        if self._has_google_creds():
            loop = asyncio.get_running_loop()
            token = await loop.run_in_executor(None, _google_access_token)
            if token:
                google_result = {"ok": True, "detail": "credentials valid"}
            else:
                google_result = {"ok": False, "detail": "credentials invalid or expired"}

        return {
            "ok": el_result["ok"] or google_result["ok"],
            "elevenlabs": el_result,
            "google_tts": google_result,
        }


async def _gtts_stream_bytes(text: str, language: str) -> AsyncGenerator[bytes, None]:
    """Async wrapper yielding gTTS MP3 bytes in chunks."""
    mp3 = await _gtts_synth(text, language)
    for i in range(0, len(mp3), 4096):
        yield mp3[i:i + 4096]


# ── Global singleton ──────────────────────────────────────────────────────────

_tts_service: Optional[CloudTTSService] = None


def get_tts_service() -> CloudTTSService:
    """Get or create the global CloudTTSService instance."""
    global _tts_service
    if _tts_service is None:
        _tts_service = CloudTTSService()
    return _tts_service


# Alias for any import that still references the old class name
PiperTTSService = CloudTTSService
