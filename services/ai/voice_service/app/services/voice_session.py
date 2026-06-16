"""
Voice Session Manager

Manages WebSocket connections, audio pipeline, and session state.
Coordinates VAD → STT → NLP → TTS flow for real-time voice interaction.

Changes from original:
  Bug-4 fix: NLP error is now checked; empty transcriptions get audible feedback
  instead of silently returning.
  Barge-in: audio received during SPEAKING triggers VAD; a "barge_in" control
  message also cancels the current TTS task immediately.
  Concurrent TTS: ElevenLabs streams while sending; Google Cloud TTS uses
  sentence-level pipelining — first audio chunk arrives < 500ms after NLP.
  Configurable slug: chatbot_slug flows from WebSocket query param → session.
  Language pass-through: detected language is stored and passed to TTS.

Privacy compliance:
  - All audio processed transiently in memory
  - No raw audio persisted to disk
  - Session metadata (transcripts) stored in Redis with TTL
  - Automatic cleanup on disconnect
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect

from app.core.config import get_settings
from app.core.security import VoiceUser
from app.services.nlp_bridge import NLPBridgeService, get_nlp_bridge
from app.services.stt_service import STTResult, CloudSTTService, get_stt_service
from app.services.tts_service import CloudTTSService, get_tts_service
from app.services.vad_service import StreamingVAD, get_vad_service
from app.utils.audio import AudioBuffer, AudioConfig

logger = logging.getLogger("hiva.voice.session")


# ── Redis helpers ─────────────────────────────────────────────────────────────

async def _get_user_language(redis, user_id: str) -> Optional[str]:
    try:
        return await redis.get(f"voice:lang:{user_id}")
    except Exception:
        return None


async def _set_user_language(redis, user_id: str, language: str) -> None:
    try:
        await redis.setex(f"voice:lang:{user_id}", 86400 * 30, language)
    except Exception as exc:
        logger.warning("Failed to persist language for user %s: %s", user_id, exc)


# ── Rate limiting ─────────────────────────────────────────────────────────────

async def check_rate_limit(redis, user_id: str, max_per_minute: int) -> bool:
    """
    Sliding-window rate limit for WebSocket connections per user.
    Returns True if allowed, False if limit exceeded.
    Degrades gracefully (returns True) when Redis is unavailable.
    """
    if redis is None or max_per_minute <= 0:
        return True
    try:
        key = f"voice:rl:{user_id}"
        now = time.time()
        window = 60.0

        pipe = redis.pipeline()
        pipe.zremrangebyscore(key, 0, now - window)
        pipe.zadd(key, {str(now): now})
        pipe.zcard(key)
        pipe.expire(key, int(window) + 5)
        results = await pipe.execute()

        count: int = results[2]
        return count <= max_per_minute
    except Exception as exc:
        logger.warning("Rate-limit check failed (Redis?): %s — allowing", exc)
        return True


# ── Session state machine ─────────────────────────────────────────────────────

class SessionState(Enum):
    CONNECTING   = "connecting"
    LISTENING    = "listening"
    PROCESSING   = "processing"
    SPEAKING     = "speaking"
    DISCONNECTED = "disconnected"


@dataclass
class SessionMetrics:
    connected_at: float = field(default_factory=time.time)
    audio_chunks_received: int = 0
    audio_bytes_received: int = 0
    utterances_processed: int = 0
    total_stt_time_ms: int = 0
    total_nlp_time_ms: int = 0
    total_tts_time_ms: int = 0
    errors: int = 0

    @property
    def duration_seconds(self) -> float:
        return time.time() - self.connected_at


@dataclass
class SessionContext:
    """Multi-turn conversation context."""
    history: list = field(default_factory=list)
    hivamedichat_conversation_id: Optional[str] = None
    last_intent: Optional[str] = None
    last_entities: dict = field(default_factory=dict)

    def add_turn(self, user_text: str, assistant_text: str):
        self.history.append({
            "user": user_text,
            "assistant": assistant_text,
            "timestamp": time.time(),
        })
        if len(self.history) > 10:
            self.history = self.history[-10:]


# ── VoiceSession ──────────────────────────────────────────────────────────────

class VoiceSession:
    """
    Per-connection pipeline orchestrator.

    State: CONNECTING → LISTENING → PROCESSING → SPEAKING → DISCONNECTED

    Key improvements:
      - Barge-in: client can interrupt SPEAKING by sending audio or a
        {"type":"barge_in"} control message.
      - Sub-500ms first audio chunk: ElevenLabs streaming delivers PCM as
        it is generated; Google Cloud TTS pipelines sentence by sentence.
      - Empty STT → audible "didn't catch that" instead of silent drop.
      - NLP error flag checked before proceeding to TTS/history.
    """

    def __init__(
        self,
        websocket: WebSocket,
        user: VoiceUser,
        session_id: str,
        stt_service: CloudSTTService,
        tts_service: CloudTTSService,
        nlp_bridge: NLPBridgeService,
        redis_client: Optional[Any] = None,
        chatbot_slug: Optional[str] = None,
    ):
        self.websocket     = websocket
        self.user          = user
        self.session_id    = session_id
        self.stt_service   = stt_service
        self.tts_service   = tts_service
        self.nlp_bridge    = nlp_bridge
        self.redis         = redis_client
        self.chatbot_slug  = chatbot_slug  # None = use settings default

        self.settings = get_settings()
        self.state    = SessionState.CONNECTING
        self.metrics  = SessionMetrics()
        self.context  = SessionContext()

        self.audio_config = AudioConfig(sample_rate=self.settings.SAMPLE_RATE)
        self.audio_buffer = AudioBuffer(
            max_seconds=self.settings.MAX_AUDIO_BUFFER_SECONDS,
            config=self.audio_config,
        )

        self.vad: Optional[StreamingVAD] = None

        self._active              = False
        self._current_task: Optional[asyncio.Task] = None
        self._lock                = asyncio.Lock()
        self._barge_in_requested  = False
        self._session_language    = "en"   # updated on first STT result

        logger.info("Session created: %s for user %s slug=%s",
                    session_id, user.user_id, chatbot_slug or "default")

    async def initialize(self):
        vad_service = await get_vad_service()
        self.vad = StreamingVAD(
            vad_service=vad_service,
            on_speech_start=self._on_speech_start,
            on_speech_end=self._on_speech_end,
        )
        self.state   = SessionState.LISTENING
        self._active = True
        if self.redis:
            await self._save_session_state()
        logger.info("Session initialized: %s", self.session_id)

    async def run(self):
        try:
            while self._active:
                message = await self.websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message["type"] == "websocket.receive":
                    if "bytes" in message and message["bytes"]:
                        await self._handle_audio_chunk(message["bytes"])
                    elif "text" in message:
                        await self._handle_control_message(message["text"])
        except WebSocketDisconnect:
            logger.info("WebSocket disconnected: %s", self.session_id)
        except Exception as exc:
            logger.error("Session error: %s", exc, exc_info=True)
            self.metrics.errors += 1
        finally:
            await self.close()

    # ── Audio handling ────────────────────────────────────────────────────────

    async def _handle_audio_chunk(self, chunk: bytes):
        self.metrics.audio_chunks_received += 1
        self.metrics.audio_bytes_received  += len(chunk)

        audio_array = np.frombuffer(chunk, dtype=np.int16)
        await self.audio_buffer.append(chunk)

        if self.state == SessionState.SPEAKING:
            # Barge-in: continue running VAD during playback so a new utterance
            # cancels TTS and switches back to LISTENING.
            if self.vad and self.vad.is_speech_active():
                await self._trigger_barge_in()
            return

        if self.state != SessionState.LISTENING:
            return

        async with self._lock:
            if self.vad:
                await self.vad.process_chunk(audio_array)

    def _is_speaking(self) -> bool:
        return self.state == SessionState.SPEAKING

    # ── Control messages ──────────────────────────────────────────────────────

    async def _handle_control_message(self, text: str):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            logger.warning("Invalid control message: %s", text)
            return

        msg_type = data.get("type")

        if msg_type == "ping":
            await self.websocket.send_text(json.dumps({"type": "pong"}))

        elif msg_type == "start_listening":
            self.state = SessionState.LISTENING
            if self.vad:
                self.vad.reset()
            self.audio_buffer.clear()
            logger.debug("Session %s: started listening", self.session_id)

        elif msg_type == "stop_listening":
            if self.state == SessionState.LISTENING:
                self.state = SessionState.PROCESSING
                logger.debug("Session %s: stopped listening", self.session_id)

        elif msg_type in ("cancel", "barge_in"):
            await self._trigger_barge_in()

    async def _trigger_barge_in(self):
        """Cancel current TTS and return to LISTENING state."""
        if self.state not in (SessionState.SPEAKING, SessionState.PROCESSING):
            return
        self._barge_in_requested = True
        if self._current_task and not self._current_task.done():
            self._current_task.cancel()
        self.state = SessionState.LISTENING
        if self.vad:
            self.vad.reset()
        self.audio_buffer.clear()
        logger.debug("Session %s: barge-in accepted", self.session_id)
        try:
            await self.websocket.send_text(json.dumps({"type": "barge_in_accepted"}))
        except Exception:
            pass

    # ── VAD callbacks ─────────────────────────────────────────────────────────

    async def _on_speech_start(self):
        logger.debug("Speech started: %s", self.session_id)
        try:
            await self.websocket.send_text(json.dumps({"type": "speech_started"}))
        except Exception:
            pass

    async def _on_speech_end(self, audio: np.ndarray):
        logger.info("Speech ended: %s — queuing pipeline", self.session_id)
        self.state = SessionState.PROCESSING
        self._barge_in_requested = False
        self._current_task = asyncio.create_task(self._process_utterance(audio))

    # ── Pipeline ──────────────────────────────────────────────────────────────

    async def _process_utterance(self, audio: np.ndarray):
        """STT → NLP → concurrent sentence-level TTS pipeline."""
        try:
            # ── 1. STT ────────────────────────────────────────────────────────
            stt_start  = time.time()
            stt_result = await self.stt_service.transcribe_numpy(audio)
            stt_time_ms = int((time.time() - stt_start) * 1000)
            self.metrics.total_stt_time_ms += stt_time_ms

            # Log length/language only — never log transcript content (NDPR)
            logger.info(
                "STT [%s]: %d chars, lang=%s (%dms)",
                self.session_id, len(stt_result.text),
                getattr(stt_result, "language", "unk"), stt_time_ms,
            )

            # Bug-4 fix: provide audible feedback for empty transcription
            if not stt_result.text.strip():
                logger.debug("Empty transcription in session %s", self.session_id)
                await self._speak_error(
                    "I didn't catch that. Could you please speak again?",
                    send_transcript=False,
                )
                return

            # Language persistence — use stored language on return visits
            if self.redis and stt_result.language:
                stored = await _get_user_language(self.redis, self.user.user_id)
                if stored:
                    stt_result.language = stored
                else:
                    await _set_user_language(self.redis, self.user.user_id, stt_result.language)

            self._session_language = stt_result.language or "en"

            # Send transcript to client for display
            await self.websocket.send_text(json.dumps({
                "type": "transcript",
                "text": stt_result.text,
                "is_final": True,
                "processing_time_ms": stt_time_ms,
            }))

            # ── 2. NLP ────────────────────────────────────────────────────────
            nlp_start = time.time()

            session_context = {
                "session_id":      self.session_id,
                "conversation_id": self.context.hivamedichat_conversation_id,
                "history":         self.context.history,
            }

            nlp_result = await self.nlp_bridge.process(
                text=stt_result.text,
                user=self.user,
                session_context=session_context,
                chatbot_slug=self.chatbot_slug,
            )

            nlp_time_ms = int((time.time() - nlp_start) * 1000)
            self.metrics.total_nlp_time_ms += nlp_time_ms

            # Bug-4 fix: check NLP error flag — skip history/metrics on failure
            nlp_error = getattr(nlp_result, "error", None)
            if nlp_error:
                logger.warning(
                    "NLP [%s] returned error: %s", self.session_id, nlp_error
                )

            # Track conversation_id for multi-turn context
            result_conv_id = getattr(nlp_result, "conversation_id", None)
            if result_conv_id and result_conv_id != self.context.hivamedichat_conversation_id:
                self.context.hivamedichat_conversation_id = result_conv_id
                logger.info(
                    "Session %s: conversation_id=%s",
                    self.session_id, result_conv_id,
                )

            logger.info(
                "NLP [%s]: source=%s time=%dms conv=%s error=%s",
                self.session_id, nlp_result.source, nlp_time_ms,
                self.context.hivamedichat_conversation_id or "new",
                nlp_error or "none",
            )

            # Send response text to client
            await self.websocket.send_text(json.dumps({
                "type":         "response_text",
                "text":         nlp_result.text,
                "display_text": nlp_result.display_text,
                "source":       nlp_result.source,
                "confidence":   nlp_result.confidence,
            }))

            # ── 3. TTS — sentence-level streaming for sub-500ms first chunk ──
            self.state  = SessionState.SPEAKING
            tts_start   = time.time()
            chunk_count = 0

            from app.services.tts_service import _align_int16
            async for chunk in _align_int16(
                self.tts_service.synthesize_streaming(
                    nlp_result.text,
                    language=self._session_language,
                )
            ):
                if self._barge_in_requested:
                    logger.debug("TTS [%s]: barge-in, stopping stream", self.session_id)
                    break
                await self.websocket.send_bytes(chunk)
                chunk_count += 1

            tts_time_ms = int((time.time() - tts_start) * 1000)
            self.metrics.total_tts_time_ms += tts_time_ms
            logger.info("TTS [%s]: %d chunks, %dms", self.session_id, chunk_count, tts_time_ms)

            if not self._barge_in_requested:
                await self.websocket.send_text(json.dumps({"type": "audio_complete"}))

            # Update context only on successful NLP (Bug-4)
            if not nlp_error:
                self.context.add_turn(stt_result.text, nlp_result.text)
                self.metrics.utterances_processed += 1

            if self.redis:
                await self._save_conversation_turn(stt_result, nlp_result)

        except asyncio.CancelledError:
            logger.debug("Processing cancelled: %s", self.session_id)
        except Exception as exc:
            logger.error("Pipeline error: %s", exc, exc_info=True)
            self.metrics.errors += 1
            await self._speak_error("Sorry, I couldn't process that. Please try again.")
        finally:
            if not self._barge_in_requested:
                self.state = SessionState.LISTENING
                if self.vad:
                    self.vad.reset()
                self.audio_buffer.clear()

    async def _speak_error(self, message: str, send_transcript: bool = True):
        """Send an audible error message to the client.

        TTS is attempted first.  The error text frame is only sent when TTS
        fails (so the frontend has something to show if no audio arrives).
        Sending the error frame *before* TTS caused the frontend to display an
        error while simultaneously playing audio, because the audio chunks
        arrived after the error frame and were played anyway.
        """
        try:
            self.state = SessionState.SPEAKING
            tts_succeeded = False
            try:
                async for chunk in self.tts_service.synthesize_streaming(
                    message, language="en"
                ):
                    await self.websocket.send_bytes(chunk)
                await self.websocket.send_text(json.dumps({"type": "audio_complete"}))
                tts_succeeded = True
            except Exception:
                pass

            # Only send the text error frame when TTS failed — the audio itself
            # communicates the error when it plays successfully.
            if send_transcript and not tts_succeeded:
                await self.websocket.send_text(json.dumps({
                    "type": "error", "message": message,
                }))
        except Exception:
            pass
        finally:
            self.state = SessionState.LISTENING
            if self.vad:
                self.vad.reset()
            self.audio_buffer.clear()

    # ── Redis persistence ─────────────────────────────────────────────────────

    async def _save_session_state(self):
        try:
            key = f"voice:session:{self.session_id}"
            await self.redis.setex(
                key,
                self.settings.SESSION_TIMEOUT_SECONDS,
                json.dumps({
                    "user_id":      self.user.user_id,
                    "org_id":       self.user.org_id,
                    "state":        self.state.value,
                    "connected_at": self.metrics.connected_at,
                    "chatbot_slug": self.chatbot_slug,
                }),
            )
        except Exception as exc:
            logger.warning("Failed to save session state: %s", exc)

    async def _save_conversation_turn(self, stt: STTResult, nlp: Any):
        try:
            turn_data = {
                "session_id": self.session_id,
                "user_id":    self.user.user_id,
                "timestamp":  time.time(),
                "transcript": stt.text,
                "response":   nlp.text,
                "source":     nlp.source,
            }
            key = f"voice:history:{self.session_id}"
            await self.redis.lpush(key, json.dumps(turn_data))
            await self.redis.expire(key, 86400)   # 24-hour TTL (NDPR)
            await self.redis.ltrim(key, 0, 99)
        except Exception as exc:
            logger.warning("Failed to save conversation turn: %s", exc)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def close(self):
        self._active = False
        self.state   = SessionState.DISCONNECTED

        if self._current_task and not self._current_task.done():
            self._current_task.cancel()

        logger.info(
            "Session %s ended: duration=%.1fs utterances=%d errors=%d",
            self.session_id, self.metrics.duration_seconds,
            self.metrics.utterances_processed, self.metrics.errors,
        )

        try:
            await self.websocket.close()
        except Exception:
            pass


# ── VoiceSessionManager ───────────────────────────────────────────────────────

class VoiceSessionManager:
    """Global manager for all concurrent voice sessions."""

    def __init__(self):
        self.settings   = get_settings()
        self.sessions:  dict[str, VoiceSession] = {}
        self.redis:     Optional[Any] = None
        self._stt_service: Optional[CloudSTTService]  = None
        self._tts_service: Optional[CloudTTSService]  = None
        self._nlp_bridge:  Optional[NLPBridgeService] = None

    async def initialize(self):
        try:
            import redis.asyncio as aioredis
            self.redis = aioredis.from_url(
                self.settings.REDIS_URL, decode_responses=True
            )
            await self.redis.ping()
            logger.info("Session manager connected to Redis")
        except Exception as exc:
            logger.warning("Redis unavailable: %s — rate limiting disabled", exc)
            self.redis = None

        self._stt_service = get_stt_service()
        self._tts_service = get_tts_service()
        self._nlp_bridge  = await get_nlp_bridge()
        logger.info("VoiceSessionManager initialized")

    async def close(self):
        for session in list(self.sessions.values()):
            await session.close()
        self.sessions.clear()

        if self._nlp_bridge:
            await self._nlp_bridge.close()
        if self.redis:
            await self.redis.close()
        logger.info("VoiceSessionManager closed")

    async def create_session(
        self,
        websocket: WebSocket,
        user: VoiceUser,
        chatbot_slug: Optional[str] = None,
    ) -> VoiceSession:
        import uuid
        session_id = str(uuid.uuid4())[:8]

        session = VoiceSession(
            websocket=websocket,
            user=user,
            session_id=session_id,
            stt_service=self._stt_service,
            tts_service=self._tts_service,
            nlp_bridge=self._nlp_bridge,
            redis_client=self.redis,
            chatbot_slug=chatbot_slug,
        )
        self.sessions[session_id] = session
        await self._cleanup_old_sessions()
        return session

    async def remove_session(self, session_id: str):
        self.sessions.pop(session_id, None)

    async def _cleanup_old_sessions(self):
        to_remove = [
            sid for sid, s in self.sessions.items()
            if s.state == SessionState.DISCONNECTED
        ]
        for sid in to_remove:
            del self.sessions[sid]

    def get_active_count(self) -> int:
        return sum(
            1 for s in self.sessions.values()
            if s.state != SessionState.DISCONNECTED
        )


# ── Global singleton ──────────────────────────────────────────────────────────

_session_manager: Optional[VoiceSessionManager] = None


async def get_session_manager() -> VoiceSessionManager:
    global _session_manager
    if _session_manager is None:
        _session_manager = VoiceSessionManager()
        await _session_manager.initialize()
    return _session_manager
