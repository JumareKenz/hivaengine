"""
Voice pipeline — three self-contained, import-safe functions.

    detectLanguage(text)                        → str    pure / no IO
    transcribeAudio(audio_data, hint_language)  → dict   never raises
    synthesizeSpeech(text, language, ...)       → dict   never raises

All audio in/out is raw bytes.  No ffmpeg dependency — callers must supply
WAV-wrapped PCM (the browser test UI encodes WAV client-side in JS).
"""

import asyncio
import io
import logging
import os
import time
from typing import Optional

import httpx

logger = logging.getLogger("hiva.voice.pipeline")


# ── Language detection ────────────────────────────────────────────────────────

_WORD_SETS: dict[str, set[str]] = {
    "ha": {
        "da", "mai", "na", "ba", "don", "ina", "sun", "ko", "shi", "ta",
        "kai", "mun", "suna", "wannan", "wani", "amma", "ya", "ce", "kuma",
        "yau", "gobe", "lafiya", "yaya", "sannu", "nagode", "ranka",
    },
    "yo": {
        "ni", "ti", "si", "ati", "fun", "naa", "lo", "wa", "se", "bi",
        "mo", "je", "ko", "pe", "tabi", "oju", "eku", "jowo", "ese",
        "bawo", "pelu", "ile", "omi", "ogun", "ibo", "beeni", "rara",
    },
    "ig": {
        "na", "nke", "ya", "ha", "bu", "ndi", "ga", "di", "ime", "oge",
        "maka", "ebe", "otu", "site", "nye", "bia", "nna", "nne", "chi",
        "udo", "ndewo", "daalu", "biko", "mgbe", "obi",
    },
    "pcm": {
        "dey", "dem", "una", "wetin", "abeg", "oga", "wahala", "wey",
        "sabi", "chop", "pikin", "comot", "naim", "sef", "joor", "ehen",
        "shey", "gbege", "yab", "yarn",
    },
}


def detectLanguage(text: str) -> str:
    """
    Heuristic language detector.  No IO, no models, < 1 ms.

    Scores token overlap against Hausa / Yoruba / Igbo / Nigerian Pidgin word
    sets.  Returns the best ISO 639-1 code (or 'pcm' for Pidgin), falling back
    to 'en' when no language scores ≥ 2 matching tokens.
    """
    tokens = set(text.lower().split())
    scores = {lang: len(tokens & words) for lang, words in _WORD_SETS.items()}
    best_lang, best_score = max(scores.items(), key=lambda kv: kv[1])
    return best_lang if best_score >= 2 else "en"


# ── STT ───────────────────────────────────────────────────────────────────────


_LANG_NAME_TO_CODE: dict[str, str] = {
    "english": "en", "hausa": "ha", "yoruba": "yo", "igbo": "ig",
    "pidgin": "pcm", "nigerian pidgin": "pcm", "french": "fr",
    "arabic": "ar", "swahili": "sw", "portuguese": "pt",
}

def _normalize_language(lang: str) -> str:
    """Convert full language name (e.g. 'English') to ISO 639-1 code ('en')."""
    if not lang:
        return "en"
    lower = lang.lower().strip()
    return _LANG_NAME_TO_CODE.get(lower, lower[:2] if len(lower) >= 2 else "en")


def _resample_to_16k(audio_data: bytes) -> bytes:
    """
    Convert any audio to 16 kHz mono 16-bit WAV using ffmpeg.
    whisper-cli only accepts this exact format.
    Returns original bytes if ffmpeg is unavailable or fails.
    """
    import subprocess, tempfile

    in_path = out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(audio_data)
            in_path = f.name
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            out_path = f.name

        subprocess.run(
            ["ffmpeg", "-y", "-i", in_path,
             "-ar", "16000", "-ac", "1", "-sample_fmt", "s16", out_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
        )
        with open(out_path, "rb") as f:
            return f.read()
    except Exception as exc:
        logger.warning("ffmpeg resample failed (%s), passing original bytes", exc)
        return audio_data
    finally:
        for p in (in_path, out_path):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass


async def _transcribe_local(
    audio_data: bytes,
    hint_language: Optional[str],
    t0: float,
) -> dict:
    """
    Fallback STT: resample audio to 16 kHz, then run whisper-cli as a subprocess.
    Uses --no-prints -nt so stdout is plain transcript text with no timestamps.
    Never raises.
    """
    import tempfile

    exe   = os.getenv("VOICE_WHISPER_EXECUTABLE", "/usr/local/bin/whisper-cli")
    model = os.getenv("VOICE_WHISPER_MODEL_PATH", "/app/models/ggml-medium-q5_0.bin")

    # whisper-cli requires 16 kHz mono — resample if browser sent a different rate
    loop = asyncio.get_running_loop()
    audio_data = await loop.run_in_executor(None, _resample_to_16k, audio_data)

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(audio_data)
            tmp_path = f.name

        # --no-prints  : suppress progress/debug, emit only transcript
        # -nt          : no timestamps → plain lines of text on stdout
        # -t 4         : use 4 threads
        cmd = [exe, "-m", model, "-f", tmp_path, "--no-prints", "-nt", "-t", "4"]
        if hint_language and hint_language not in ("en", "auto"):
            cmd += ["-l", hint_language]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=60.0)

        text = stdout.decode(errors="ignore").strip()

        return {
            "text":          text,
            "language":      hint_language or "en",
            "duration_ms":   0,
            "processing_ms": int((time.monotonic() - t0) * 1000),
            "error":         None if text else "local whisper returned empty transcript",
        }

    except asyncio.TimeoutError:
        logger.warning("Local whisper-cli timed out after 60 s")
        return {"text": "", "language": hint_language or "en", "duration_ms": 0,
                "processing_ms": int((time.monotonic() - t0) * 1000), "error": "local STT timeout"}
    except Exception as exc:
        logger.warning("Local whisper-cli failed: %s", exc)
        return {"text": "", "language": hint_language or "en", "duration_ms": 0,
                "processing_ms": int((time.monotonic() - t0) * 1000), "error": str(exc)}
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


async def _transcribe_cloud(
    audio_data: bytes,
    hint_language: Optional[str],
    t0: float,
    api_key: str,
    base_url: str,
    model: str,
    provider_name: str,
) -> Optional[dict]:
    """
    Call an OpenAI-compatible Whisper transcription endpoint via httpx.
    Returns a result dict on success, None on failure (caller should fallback).
    """
    try:
        url = f"{base_url.rstrip('/')}/audio/transcriptions"
        files = {"file": ("audio.wav", audio_data, "audio/wav")}
        data: dict = {"model": model, "response_format": "verbose_json"}
        if hint_language:
            data["language"] = hint_language

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                files=files,
                data=data,
            )
            resp.raise_for_status()
            result = resp.json()

        detected_lang = _normalize_language(result.get("language") or hint_language or "en")
        duration_s    = float(result.get("duration") or 0)

        return {
            "text":          result.get("text", "").strip(),
            "language":      detected_lang,
            "duration_ms":   int(duration_s * 1000),
            "processing_ms": int((time.monotonic() - t0) * 1000),
            "error":         None,
        }
    except Exception as exc:
        logger.warning("%s Whisper failed, trying next option: %s", provider_name, exc)
        return None


async def transcribeAudio(
    audio_data: bytes,
    hint_language: Optional[str] = None,
) -> dict:
    """
    Transcribe audio.  Strategy (first available wins):
      1. Groq Whisper API    — when VOICE_GROQ_API_KEY or GROQ_API_KEY is set (~1-2s)
      2. OpenAI Whisper API  — when VOICE_OPENAI_API_KEY or OPENAI_API_KEY is set (~2-4s)
      3. Local whisper-cli   — fallback (no key required, slow on CPU)

    Expects WAV-wrapped PCM; will resample to 16 kHz before local STT.
    Never raises.  On failure ``error`` is set and ``text`` is empty.

    Returns::

        {
            "text":          str,
            "language":      str,
            "duration_ms":   int,
            "processing_ms": int,
            "error":         str | None,
        }
    """
    t0 = time.monotonic()

    # 1. Groq Whisper (fastest — whisper-large-v3-turbo, ~1-2s RTT)
    groq_key = (
        os.getenv("VOICE_GROQ_API_KEY", "")
        or os.getenv("GROQ_API_KEY", "")
    )
    if groq_key:
        result = await _transcribe_cloud(
            audio_data, hint_language, t0,
            api_key=groq_key,
            base_url="https://api.groq.com/openai/v1",
            model="whisper-large-v3-turbo",
            provider_name="Groq",
        )
        if result is not None:
            return result

    # 2. OpenAI Whisper
    openai_key = (
        os.getenv("VOICE_OPENAI_API_KEY", "")
        or os.getenv("OPENAI_API_KEY", "")
    )
    if openai_key:
        result = await _transcribe_cloud(
            audio_data, hint_language, t0,
            api_key=openai_key,
            base_url="https://api.openai.com/v1",
            model="whisper-1",
            provider_name="OpenAI",
        )
        if result is not None:
            return result

    # 3. Local whisper-cli fallback
    return await _transcribe_local(audio_data, hint_language, t0)


# ── TTS ───────────────────────────────────────────────────────────────────────

# ElevenLabs — premade voices accessible on free tier (~0.5s)
_ELEVENLABS_VOICE_ID = "cgSgspJ2msm6clMCkdW9"  # Jessica — clear, professional
_ELEVENLABS_MODEL    = "eleven_turbo_v2_5"


async def synthesizeSpeech(
    text: str,
    language: str = "en",
    yarngpt_api_key: str = "",   # kept for signature compat, unused
    yarngpt_base_url: str = "",
) -> dict:
    """
    Synthesize speech via ElevenLabs (~0.5s). Falls back to Google TTS.
    Never raises. On total failure audio=b"" and error is set.
    """
    from app.services.tts_service import truncate_for_tts
    text = truncate_for_tts(text)

    el_key = (
        os.getenv("VOICE_ELEVENLABS_API_KEY", "")
        or os.getenv("ELEVENLABS_API_KEY", "")
    )

    if el_key:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{_ELEVENLABS_VOICE_ID}",
                    headers={
                        "xi-api-key": el_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "text": text,
                        "model_id": _ELEVENLABS_MODEL,
                        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
                    },
                )
                resp.raise_for_status()
                return {
                    "audio": resp.content,
                    "format": "mp3",
                    "provider": "elevenlabs",
                    "language": language,
                    "error": None,
                }
        except Exception as exc:
            logger.warning("ElevenLabs TTS failed (%s) — falling back to Google TTS", exc)

    # Google TTS last-resort fallback
    try:
        from gtts import gTTS
        lang_map = {"ha": "ha", "yo": "yo", "ig": "ig", "pcm": "en", "en": "en"}
        loop = asyncio.get_running_loop()

        def _gtts_sync():
            tts = gTTS(text=text, lang=lang_map.get(language, "en"), slow=False)
            buf = io.BytesIO()
            tts.write_to_fp(buf)
            return buf.getvalue()

        audio = await asyncio.wait_for(loop.run_in_executor(None, _gtts_sync), timeout=10.0)
        return {"audio": audio, "format": "mp3", "provider": "google_tts", "language": language, "error": None}
    except Exception as exc:
        logger.error("Google TTS also failed: %s", exc)
        return {"audio": b"", "format": "mp3", "provider": "none", "language": language, "error": str(exc)}
