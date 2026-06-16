"""
Voice HTTP API routes — stateless REST companion to the WebSocket stream.

    POST /api/voice/process   — full STT → NLP → TTS pipeline (VOICE_ENABLED)
    GET  /api/voice/health    — provider health + latencies (always available)
    GET  /api/voice/test      — browser push-to-talk UI  (VOICE_TEST_UI_ENABLED)
"""

import asyncio
import base64
import io
import logging
import os
import re
import time
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse

from app.core.config import get_settings
from app.services.nlp_bridge import get_hivamedichat_bridge
from app.services.voice_pipeline import detectLanguage, synthesizeSpeech, transcribeAudio

logger = logging.getLogger("hiva.voice.process")
router = APIRouter()


def _voice_clean(text: str, max_chars: int = 800) -> str:
    """
    Prepare NLP answer for TTS: strip markdown formatting, then truncate at
    the nearest sentence boundary within max_chars.

    The full answer is still returned in the JSON response; only the audio
    input is shortened.
    """
    # Strip bold/italic markers
    text = re.sub(r'\*+([^*\n]+)\*+', r'\1', text)
    # Strip markdown headers
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    # Convert bullet/dash list items to sentence fragments
    text = re.sub(r'\n\s*[-*]\s+', '. ', text)
    # Collapse whitespace and clean up stray punctuation from list conversion
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'\s+\.', '.', text)   # " ." → "."
    text = re.sub(r'\.{2,}', '.', text)  # ".." → "."

    if len(text) <= max_chars:
        return text

    # Prefer cutting at a sentence end (. ! ?) in the second half of max_chars
    for marker in ('.', '!', '?'):
        idx = text.rfind(marker, max_chars // 2, max_chars)
        if idx != -1:
            return text[:idx + 1].strip()

    # Fall back to word boundary
    idx = text.rfind(' ', 0, max_chars)
    return (text[:idx] + '...').strip() if idx > 0 else text[:max_chars]


# ── Feature flag guard ────────────────────────────────────────────────────────

async def _require_voice_enabled() -> None:
    if not get_settings().ENABLED:
        raise HTTPException(status_code=404, detail="Not found")


async def _require_voice_models_ready() -> None:
    """Return 503 if cloud STT/TTS APIs are not configured."""
    import os
    settings = get_settings()
    stt_ok = bool(
        os.getenv("VOICE_GROQ_API_KEY") or os.getenv("GROQ_API_KEY") or settings.GROQ_API_KEY
        or os.getenv("VOICE_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or settings.OPENAI_API_KEY
    )
    if not stt_ok:
        raise HTTPException(
            status_code=503,
            detail=(
                "Voice service not ready: no cloud STT API key configured. "
                "Set VOICE_GROQ_API_KEY or VOICE_OPENAI_API_KEY."
            ),
        )


async def _require_test_ui_enabled() -> None:
    if not get_settings().TEST_UI_ENABLED:
        raise HTTPException(status_code=404, detail="Not found")


# ── POST /api/voice/transcribe ────────────────────────────────────────────────

@router.post(
    "/transcribe",
    dependencies=[Depends(_require_voice_enabled), Depends(_require_voice_models_ready)],
    summary="Speech-to-text only (no NLP, no TTS)",
)
async def voice_transcribe(
    audio: UploadFile = File(..., description="Audio file (ogg/opus, wav, mp3, m4a)"),
    language: Optional[str] = Form(None, description="ISO 639-1 language hint"),
):
    """
    Transcribe audio and return the text. No NLP, no TTS.

    Used by other services (e.g. WhatsApp voice notes) that run their own
    downstream routing and only need speech recognition.

    An empty transcript is NOT an error — the response returns
    ``{"transcript": "", "error": "empty"}`` so the caller can decide how to
    react (typically: ask the user to re-record).
    """
    try:
        audio_bytes = await audio.read()
    except Exception as exc:
        logger.error("transcribe: failed to read upload: %s", exc)
        raise HTTPException(status_code=400, detail="Could not read uploaded audio.")

    if not audio_bytes:
        return {
            "transcript": "",
            "detected_language": language or "en",
            "duration_ms": 0,
            "processing_ms": 0,
            "error": "empty_upload",
        }

    t0 = time.monotonic()
    stt = await transcribeAudio(audio_bytes, hint_language=language)
    proc_ms = int((time.monotonic() - t0) * 1000)

    transcript = (stt.get("text") or "").strip()
    return {
        "transcript": transcript,
        "detected_language": stt.get("language") or language or "en",
        "duration_ms": stt.get("duration_ms", 0),
        "processing_ms": stt.get("processing_ms", proc_ms),
        "error": stt.get("error") or ("empty" if not transcript else None),
    }


# ── POST /api/voice/process ───────────────────────────────────────────────────

@router.post(
    "/process",
    dependencies=[Depends(_require_voice_enabled), Depends(_require_voice_models_ready)],
    summary="Full voice pipeline: audio/text → NLP → speech",
)
async def voice_process(
    audio: Optional[UploadFile] = File(None, description="WAV audio file (16kHz mono 16-bit)"),
    text: Optional[str] = Form(None, description="Text input when no audio is provided"),
    language: Optional[str] = Form(None, description="ISO 639-1 language hint (auto-detected if omitted)"),
    conversation_id: Optional[str] = Form(None, description="Existing conversation UUID for multi-turn"),
):
    """
    Unified voice pipeline endpoint.

    **Audio path** — provide `audio` (multipart/form-data):
    1. Transcribe via whisper.cpp → text + detected language
    2. Pass text to NLP pipeline (hivamedichat on Port 8400)
    3. Synthesize NLP answer → YarnGPT or Google TTS
    4. Return everything as JSON including base64-encoded audio

    **Text path** — provide `text` (form field or JSON):
    1. Detect language heuristically (or use supplied `language`)
    2. Same NLP + TTS steps as above

    Returns::

        {
            "transcript": str,
            "detected_language": str,
            "answer": str,
            "conversation_id": str | null,
            "confidence_level": str,
            "audio_b64": str,         // base64-encoded MP3 or WAV
            "audio_format": str,      // "mp3" | "wav"
            "tts_provider": str,      // "yarngpt" | "google_tts" | "none"
            "stt_duration_ms": int,
            "stt_processing_ms": int,
            "errors": { "stt": str|null, "tts": str|null }
        }
    """
    if audio is None and not text:
        raise HTTPException(
            status_code=422,
            detail="Provide either an 'audio' file or a 'text' form field.",
        )

    import time as _time
    _t_start = _time.monotonic()

    settings = get_settings()
    stt_result: dict = {}
    transcript = ""
    detected_language = language or "en"

    # ── STT path ──────────────────────────────────────────────────────────────
    if audio is not None:
        try:
            audio_bytes = await audio.read()
        except Exception as exc:
            logger.error("Failed to read uploaded audio: %s", exc)
            raise HTTPException(status_code=400, detail="Could not read uploaded audio file.")
        _t_upload_done = _time.monotonic()
        logger.info("TIMING upload=%.2fs audio_bytes=%d", _t_upload_done - _t_start, len(audio_bytes))
        stt_result = await transcribeAudio(audio_bytes, hint_language=language)
        _t_stt_done = _time.monotonic()
        logger.info("TIMING stt=%.2fs text_len=%d error=%s", _t_stt_done - _t_upload_done, len(stt_result.get("text","")), stt_result.get("error"))
        transcript = stt_result["text"]
        detected_language = stt_result["language"] or detected_language

    # ── Text path ─────────────────────────────────────────────────────────────
    else:
        _t_upload_done = _time.monotonic()
        transcript = text.strip()
        if not language:
            detected_language = detectLanguage(transcript)

    if not transcript:
        raise HTTPException(
            status_code=422,
            detail="Could not extract any text. Check audio quality or provide text input.",
        )

    # ── NLP ───────────────────────────────────────────────────────────────────
    bridge = await get_hivamedichat_bridge()

    from app.core.security import VoiceUser
    anon_user = VoiceUser(user_id="voice-http", org_id=None, sub="voice-http")

    _t_nlp_start = _time.monotonic()
    try:
        nlp_response = await bridge.send_message(
            text=transcript,
            user=anon_user,
            conversation_id=conversation_id,
            session_id=None,
        )
    except Exception as exc:
        logger.error("NLP bridge error in voice_process: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="Language processing service unavailable. Please try again.",
        )
    _t_nlp_done = _time.monotonic()
    answer = nlp_response.text
    logger.info("TIMING nlp=%.2fs answer_len=%d", _t_nlp_done - _t_nlp_start, len(answer))

    # ── TTS ───────────────────────────────────────────────────────────────────
    tts_text = _voice_clean(answer)
    _t_tts_start = _time.monotonic()
    tts_result = await synthesizeSpeech(
        text=tts_text,
        language=detected_language,
        yarngpt_api_key=getattr(settings, "YARNGPT_API_KEY", ""),
        yarngpt_base_url=getattr(settings, "YARNGPT_BASE_URL", "https://yarngpt.ai"),
    )
    _t_tts_done = _time.monotonic()
    logger.info("TIMING tts=%.2fs provider=%s tts_chars=%d total=%.2fs",
                _t_tts_done - _t_tts_start, tts_result["provider"], len(tts_text),
                _t_tts_done - _t_start)

    audio_b64 = base64.b64encode(tts_result["audio"]).decode() if tts_result["audio"] else ""

    return {
        "transcript": transcript,
        "detected_language": detected_language,
        "answer": answer,
        "conversation_id": nlp_response.conversation_id,
        "confidence_level": nlp_response.confidence_level,
        "audio_b64": audio_b64,
        "audio_format": tts_result["format"],
        "tts_provider": tts_result["provider"],
        "stt_duration_ms": stt_result.get("duration_ms", 0),
        "stt_processing_ms": stt_result.get("processing_ms", 0),
        "errors": {
            "stt": stt_result.get("error"),
            "tts": tts_result.get("error"),
        },
    }


# ── GET /api/voice/health ─────────────────────────────────────────────────────

@router.get("/health", summary="Cloud provider health check — always available")
async def voice_health():
    """
    Probe cloud STT and TTS providers and report connectivity + latency.

    Cloud-only mode: no local model file checks.
    Probes: OpenRouter/Groq/OpenAI Whisper (STT chain), ElevenLabs, Google Cloud TTS (if credentials present), gTTS.

    Always returns HTTP 200.  Check ``providers.*.ok`` for individual status.
    """
    settings = get_settings()
    results: dict[str, dict] = {}

    # ── STT — OpenRouter (primary) → Groq → OpenAI; report the active one ──────
    _stt_candidates = [
        ("openrouter_stt", os.getenv("VOICE_OPENROUTER_API_KEY", "") or os.getenv("OPENROUTER_API_KEY", "") or getattr(settings, "OPENROUTER_API_KEY", ""), "https://openrouter.ai/api/v1/models"),
        ("groq_stt",       os.getenv("VOICE_GROQ_API_KEY", "")       or os.getenv("GROQ_API_KEY", "")       or settings.GROQ_API_KEY,                        "https://api.groq.com/openai/v1/models"),
        ("openai_stt",     os.getenv("VOICE_OPENAI_API_KEY", "")      or os.getenv("OPENAI_API_KEY", "")      or settings.OPENAI_API_KEY,                       "https://api.openai.com/v1/models"),
    ]
    for _label, _key, _url in _stt_candidates:
        t0 = time.monotonic()
        if not _key:
            continue
        try:
            async with httpx.AsyncClient(timeout=3.0) as c:
                r = await c.get(_url, headers={"Authorization": f"Bearer {_key}"})
            _ok, _detail = r.status_code < 500, f"HTTP {r.status_code}"
        except Exception as exc:
            _ok, _detail = False, str(exc)
        results[_label] = {"ok": _ok, "latency_ms": int((time.monotonic() - t0) * 1000), "detail": _detail}
        if _ok:
            break  # report only the active provider

    # ── ElevenLabs ────────────────────────────────────────────────────────────
    t0 = time.monotonic()
    el_key = (
        os.getenv("VOICE_ELEVENLABS_API_KEY", "") or os.getenv("ELEVENLABS_API_KEY", "")
        or getattr(settings, "ELEVENLABS_API_KEY", "")
    )
    if el_key:
        try:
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
    results["elevenlabs_tts"] = {
        "ok": el_ok,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": el_detail,
    }

    # ── Google Cloud TTS ──────────────────────────────────────────────────────
    t0 = time.monotonic()
    has_google = bool(
        os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    )
    if has_google:
        try:
            from app.services.tts_service import _google_access_token
            loop = asyncio.get_running_loop()
            token = await loop.run_in_executor(None, _google_access_token)
            google_ok     = token is not None
            google_detail = "credentials valid" if google_ok else "auth failed"
        except Exception as exc:
            google_ok, google_detail = False, str(exc)
    else:
        google_ok, google_detail = False, "no credentials"
    results["google_tts"] = {
        "ok": google_ok,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": google_detail,
    }

    # ── gTTS fallback ─────────────────────────────────────────────────────────
    t0 = time.monotonic()
    try:
        import io as _io
        from gtts import gTTS

        def _probe():
            buf = _io.BytesIO()
            gTTS(text="test", lang="en", slow=False).write_to_fp(buf)
            return len(buf.getvalue()) > 0

        loop = asyncio.get_running_loop()
        gtts_ok     = await asyncio.wait_for(loop.run_in_executor(None, _probe), timeout=5.0)
        gtts_detail = "ok"
    except asyncio.TimeoutError:
        gtts_ok, gtts_detail = False, "timed out after 5s"
    except Exception as exc:
        gtts_ok, gtts_detail = False, str(exc)
    results["gtts_fallback"] = {
        "ok": gtts_ok,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": gtts_detail,
    }

    ok_count = sum(1 for r in results.values() if r["ok"])
    if ok_count >= 3:
        overall = "healthy"
    elif ok_count >= 1:
        overall = "degraded"
    else:
        overall = "unavailable"

    return {"status": overall, "mode": "cloud", "providers": results}


# ── GET /api/voice/test ───────────────────────────────────────────────────────

_TEST_UI_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>HIVA Voice Test</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: #0f172a; color: #e2e8f0; min-height: 100vh;
    display: flex; flex-direction: column; align-items: center;
    padding: 2rem 1rem;
  }
  h1 { font-size: 1.5rem; font-weight: 700; color: #38bdf8; margin-bottom: 0.25rem; }
  .subtitle { font-size: 0.85rem; color: #64748b; margin-bottom: 2rem; }
  .card {
    background: #1e293b; border-radius: 1rem; padding: 1.5rem;
    width: 100%; max-width: 560px; margin-bottom: 1rem;
    border: 1px solid #334155;
  }
  .lang-tabs { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-bottom: 1.5rem; }
  .lang-btn {
    padding: 0.4rem 0.9rem; border-radius: 9999px; border: 1px solid #334155;
    background: #0f172a; color: #94a3b8; cursor: pointer; font-size: 0.85rem;
    transition: all 0.15s;
  }
  .lang-btn.active { background: #0ea5e9; border-color: #0ea5e9; color: #fff; }
  .ptt-wrap { display: flex; flex-direction: column; align-items: center; gap: 1rem; }
  #ptt {
    width: 96px; height: 96px; border-radius: 50%; border: none;
    background: #0ea5e9; color: #fff; font-size: 2rem; cursor: pointer;
    transition: background 0.15s, transform 0.1s;
    display: flex; align-items: center; justify-content: center;
    box-shadow: 0 0 0 0 rgba(14,165,233,0.4);
  }
  #ptt:hover { background: #38bdf8; }
  #ptt.recording {
    background: #ef4444;
    animation: pulse 1.2s ease-in-out infinite;
  }
  @keyframes pulse {
    0%   { box-shadow: 0 0 0 0 rgba(239,68,68,0.5); }
    70%  { box-shadow: 0 0 0 18px rgba(239,68,68,0); }
    100% { box-shadow: 0 0 0 0 rgba(239,68,68,0); }
  }
  #status { font-size: 0.85rem; color: #64748b; min-height: 1.2em; }
  #status.active { color: #34d399; }
  #status.error  { color: #f87171; }
  .result-section { margin-top: 0; }
  .result-section h2 { font-size: 0.75rem; text-transform: uppercase;
    letter-spacing: 0.08em; color: #64748b; margin-bottom: 0.5rem; }
  .result-box {
    background: #0f172a; border-radius: 0.5rem; padding: 0.75rem 1rem;
    font-size: 0.9rem; color: #e2e8f0; line-height: 1.5;
    min-height: 2.5rem; border: 1px solid #334155; margin-bottom: 1rem;
  }
  .badge {
    display: inline-block; font-size: 0.7rem; padding: 0.15rem 0.5rem;
    border-radius: 9999px; background: #1e293b; border: 1px solid #334155;
    color: #94a3b8; margin-left: 0.5rem; vertical-align: middle;
  }
  audio { width: 100%; margin-top: 0.25rem; border-radius: 0.5rem; }
  .hidden { display: none; }
  .provider-row {
    display: flex; gap: 0.5rem; align-items: center;
    font-size: 0.75rem; color: #64748b; margin-top: 0.25rem;
  }
  .dot { width: 6px; height: 6px; border-radius: 50%; background: #64748b; }
  .dot.ok { background: #34d399; }
</style>
</head>
<body>

<h1>HIVA Voice Test</h1>
<p class="subtitle">Push-to-talk · 5 languages · no WhatsApp required</p>

<div class="card">
  <div class="lang-tabs" id="langTabs">
    <button class="lang-btn active" data-lang="en">🇬🇧 English</button>
    <button class="lang-btn" data-lang="ha">🇳🇬 Hausa</button>
    <button class="lang-btn" data-lang="yo">🇳🇬 Yoruba</button>
    <button class="lang-btn" data-lang="ig">🇳🇬 Igbo</button>
    <button class="lang-btn" data-lang="pcm">🇳🇬 Pidgin</button>
  </div>

  <div class="ptt-wrap">
    <button id="ptt" title="Click to record">🎙️</button>
    <div id="status">Click the mic to start recording</div>
  </div>
</div>

<div class="card result-section" id="resultCard" style="display:none">
  <h2>Transcript <span id="sttLangBadge" class="badge"></span></h2>
  <div class="result-box" id="transcriptBox">—</div>

  <h2>AI Answer <span id="confidenceBadge" class="badge"></span></h2>
  <div class="result-box" id="answerBox">—</div>

  <h2>Voice Response</h2>
  <audio id="audioPlayer" controls></audio>
  <div class="provider-row">
    <div class="dot" id="ttsDot"></div>
    <span id="ttsProviderLabel">—</span>
  </div>
</div>

<script>
// ── State ─────────────────────────────────────────────────────────────────────
let selectedLang = "en";
let isRecording = false;
let audioCtx = null;
let mediaStream = null;
let scriptProcessor = null;
let pcmSamples = [];

// ── Language selection ────────────────────────────────────────────────────────
document.getElementById("langTabs").addEventListener("click", e => {
  const btn = e.target.closest(".lang-btn");
  if (!btn || isRecording) return;
  document.querySelectorAll(".lang-btn").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  selectedLang = btn.dataset.lang;
});

// ── WAV encoding (pure JS — no ffmpeg) ───────────────────────────────────────
function encodeWAV(samples, sampleRate) {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buf);
  function ws(offset, str) {
    for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
  }
  ws(0, "RIFF");
  view.setUint32(4,  36 + samples.length * 2, true);
  ws(8, "WAVE");
  ws(12, "fmt ");
  view.setUint32(16, 16, true);          // chunk size
  view.setUint16(20, 1,  true);          // PCM
  view.setUint16(22, 1,  true);          // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ws(36, "data");
  view.setUint32(40, samples.length * 2, true);
  let off = 44;
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
    off += 2;
  }
  return buf;
}

// ── Recording ─────────────────────────────────────────────────────────────────
const ptt    = document.getElementById("ptt");
const status = document.getElementById("status");

async function startRecording() {
  if (isRecording) return;
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    audioCtx      = new AudioContext();          // use browser's native rate; server resamples to 16 kHz
    const source  = audioCtx.createMediaStreamSource(mediaStream);
    scriptProcessor = audioCtx.createScriptProcessor(4096, 1, 1);
    pcmSamples = [];

    scriptProcessor.onaudioprocess = e => {
      const chunk = e.inputBuffer.getChannelData(0);
      pcmSamples.push(...chunk);
    };

    source.connect(scriptProcessor);
    scriptProcessor.connect(audioCtx.destination);

    isRecording = true;
    ptt.classList.add("recording");
    ptt.textContent = "⏹️";
    setStatus("Recording… click to stop", "active");
  } catch (err) {
    setStatus("Microphone error: " + err.message, "error");
  }
}

async function stopRecording() {
  if (!isRecording) return;
  isRecording = false;

  scriptProcessor.disconnect();
  mediaStream.getTracks().forEach(t => t.stop());
  await audioCtx.close();

  ptt.classList.remove("recording");
  ptt.textContent = "🎙️";
  setStatus("Processing…", "active");

  const sampleRate = audioCtx.sampleRate;      // actual browser rate (44100/48000); server resamples
  const wavBuffer  = encodeWAV(new Float32Array(pcmSamples), sampleRate);
  const blob       = new Blob([wavBuffer], { type: "audio/wav" });
  await sendToServer(blob);
}

ptt.addEventListener("click", () => {
  if (isRecording) stopRecording(); else startRecording();
});

// ── Send to /api/voice/process ────────────────────────────────────────────────
async function sendToServer(audioBlob) {
  const form = new FormData();
  form.append("audio",    audioBlob, "recording.wav");
  form.append("language", selectedLang);

  try {
    const resp = await fetch("/api/voice/process", { method: "POST", body: form });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: resp.statusText }));
      throw new Error(err.detail || resp.statusText);
    }
    const data = await resp.json();
    renderResult(data);
    setStatus("Done", "active");
  } catch (err) {
    setStatus("Error: " + err.message, "error");
  }
}

// ── Render result ─────────────────────────────────────────────────────────────
function renderResult(data) {
  const card = document.getElementById("resultCard");
  card.style.display = "";

  const langLabels = { en:"English", ha:"Hausa", yo:"Yoruba", ig:"Igbo", pcm:"Pidgin" };
  document.getElementById("sttLangBadge").textContent  = langLabels[data.detected_language] || data.detected_language;
  document.getElementById("confidenceBadge").textContent = data.confidence_level || "";
  document.getElementById("transcriptBox").textContent = data.transcript || "(empty)";
  document.getElementById("answerBox").textContent     = data.answer || "(no response)";

  const providerLabel = document.getElementById("ttsProviderLabel");
  const dot           = document.getElementById("ttsDot");
  providerLabel.textContent = data.tts_provider;
  dot.className = "dot" + (data.tts_provider !== "none" ? " ok" : "");

  const player = document.getElementById("audioPlayer");
  if (data.audio_b64) {
    const mime   = data.audio_format === "wav" ? "audio/wav" : "audio/mpeg";
    const bytes  = atob(data.audio_b64);
    const arr    = new Uint8Array(bytes.length);
    for (let i = 0; i < bytes.length; i++) arr[i] = bytes.charCodeAt(i);
    const blob   = new Blob([arr], { type: mime });
    player.src   = URL.createObjectURL(blob);
    player.play().catch(() => {});
  } else {
    player.src = "";
  }
}

function setStatus(msg, cls) {
  status.textContent = msg;
  status.className   = cls || "";
}
</script>
</body>
</html>"""


@router.get(
    "/test",
    response_class=HTMLResponse,
    dependencies=[Depends(_require_test_ui_enabled)],
    include_in_schema=False,
)
async def voice_test_ui():
    """Browser-based push-to-talk test UI. Guarded by VOICE_TEST_UI_ENABLED."""
    return HTMLResponse(content=_TEST_UI_HTML)
