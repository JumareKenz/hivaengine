"""
WhatsApp voice-note bridge — download media from Meta, transcribe on Port 8500.

Pipeline:
  1. Download .ogg/opus bytes from WhatsApp Cloud API
  2. POST multipart to Port 8500 /api/voice/transcribe
  3. Return plain transcript (or None on failure)

Kept deliberately thin: no NLP, no TTS. The WhatsApp webhook handler feeds
the transcript back into the existing text-handling pipeline so voice and
text messages share exactly one routing path.
"""

import logging
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# Hard cap below Groq Whisper's 25MB limit to leave headroom for multipart framing.
MAX_VOICE_BYTES = 20 * 1024 * 1024


async def transcribe_whatsapp_audio(
    audio_bytes: bytes,
    mime_type: str = "audio/ogg",
) -> Optional[str]:
    """
    Send audio bytes to Port 8500 and return the plain-text transcript.

    Returns None when:
      • payload exceeds MAX_VOICE_BYTES
      • the voice service is unreachable or returns non-200
      • transcription succeeds but the transcript is empty

    The caller is expected to handle None as "could not understand" and
    prompt the user to retype or re-record.
    """
    if not audio_bytes:
        return None

    if len(audio_bytes) > MAX_VOICE_BYTES:
        logger.warning(
            "WhatsApp voice note too large (%d bytes, max %d) — rejecting",
            len(audio_bytes), MAX_VOICE_BYTES,
        )
        return None

    url = f"{settings.VOICE_SERVICE_URL.rstrip('/')}/api/voice/transcribe"
    # Meta sends voice notes as audio/ogg codec=opus; filename is cosmetic.
    files = {"audio": ("voice.ogg", audio_bytes, mime_type or "audio/ogg")}

    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, files=files)
    except httpx.TimeoutException:
        logger.warning("Voice service STT timed out (%s)", url)
        return None
    except Exception as exc:
        logger.error("Voice service STT exception: %s", exc)
        return None

    if resp.status_code != 200:
        logger.error(
            "Voice service STT failed [%s]: %s", resp.status_code, resp.text[:300],
        )
        return None

    try:
        body = resp.json()
    except ValueError:
        logger.error("Voice service STT returned non-JSON body")
        return None

    transcript = (body.get("transcript") or "").strip()
    if not transcript:
        logger.info("Voice service STT returned empty transcript (error=%s)", body.get("error"))
        return None

    logger.info(
        "Voice transcript len=%d lang=%s proc=%sms",
        len(transcript),
        body.get("detected_language"),
        body.get("processing_ms"),
    )
    return transcript
