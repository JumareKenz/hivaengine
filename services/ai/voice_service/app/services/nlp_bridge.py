"""
NLP Bridge — routes transcribed voice text to the HIVA chatbot platform.

Bug-2 fix: the previous code defaulted NLP_SERVICE_URL to "http://admin_chat:8001"
(the NL-to-SQL service, which has no /api/v1/chat route) and NLP_ENDPOINT to
"/api/v1/query" (unused by this module).  Both are now corrected:
  NLP_SERVICE_URL = "http://chatbot_platform:8400"   (owns the chat endpoint)
  NLP_ENDPOINT    = "/api/v1/chat"                   (actual prefix)

The full URL is: NLP_SERVICE_URL + NLP_ENDPOINT + "/" + chatbot_slug

CHATBOT_SLUG is configurable per session via the `chatbot_slug` argument so a
single voice service can route to hiva-medichat, clinical-pph, or admin-chat.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional
from uuid import UUID

import httpx
from prometheus_client import Counter, Histogram

from app.core.config import get_settings
from app.core.security import VoiceUser

logger = logging.getLogger("hiva.voice.nlp")

METRIC_NLP_LATENCY = Histogram(
    "hiva_voice_nlp_request_latency_seconds",
    "NLP request latency",
    ["endpoint", "status"],
)
METRIC_NLP_ERRORS  = Counter(
    "hiva_voice_nlp_errors_total",
    "NLP error count",
    ["error_type"],
)
METRIC_NLP_SUCCESS = Counter(
    "hiva_voice_nlp_success_total",
    "NLP successful requests",
)


@dataclass
class HivamedichatResponse:
    """Response from the chatbot platform."""
    text: str
    conversation_id: Optional[str] = None
    confidence_level: str = "medium"
    confidence_score: float = 0.0
    is_grounded: bool = True
    citations: list = None
    metadata: dict = None
    error: Optional[str] = None

    def __post_init__(self):
        if self.citations is None:
            self.citations = []
        if self.metadata is None:
            self.metadata = {}


class HivamedichatBridge:
    """
    HTTP bridge to chatbot_platform /api/v1/chat/{slug}.

    Multi-turn context: first utterance has no conversation_id; the platform
    creates one and returns it.  Subsequent calls pass the same id.
    """

    TIMEOUT_SECONDS = 25.0
    MAX_RETRIES     = 2
    BASE_DELAY      = 0.5

    def __init__(self):
        self.settings = get_settings()
        self._client: Optional[httpx.AsyncClient] = None
        self._base_url: str = ""

    async def initialize(self):
        if self._client is not None:
            return

        self._base_url = self.settings.NLP_SERVICE_URL.rstrip("/")

        self._client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            timeout=httpx.Timeout(
                connect=5.0,
                read=self.TIMEOUT_SECONDS,
                write=5.0,
                pool=5.0,
            ),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Source": "voice-service",
            },
        )

        logger.info(
            "HivamedichatBridge initialized: base=%s endpoint=%s",
            self._base_url,
            self.settings.NLP_ENDPOINT,
        )

    async def close(self):
        if self._client:
            await self._client.aclose()
            self._client = None

    async def send_message(
        self,
        text: str,
        user: VoiceUser,
        conversation_id: Optional[str] = None,
        session_id: Optional[str] = None,
        chatbot_slug: Optional[str] = None,
    ) -> HivamedichatResponse:
        """
        Send transcribed text to the chatbot platform.

        Args:
            text:            Transcribed user speech
            user:            Authenticated voice user
            conversation_id: Existing conversation UUID (None for first turn)
            session_id:      Voice session ID (correlation only, never raised)
            chatbot_slug:    Override default slug (e.g. "clinical-pph")
        """
        if self._client is None:
            await self.initialize()

        slug = chatbot_slug or self.settings.CHATBOT_SLUG
        payload = self._build_payload(text, user, conversation_id)

        logger.info(
            "NLP request: session=%s conversation=%s user=%s text_len=%d slug=%s",
            session_id, conversation_id or "new", user.user_id, len(text), slug,
        )

        start = time.time()
        try:
            result = await self._call_with_retry(payload, session_id, slug)

            latency = time.time() - start
            METRIC_NLP_LATENCY.labels(endpoint="chat", status="success").observe(latency)
            METRIC_NLP_SUCCESS.inc()

            logger.info(
                "NLP success: latency=%.3fs conversation=%s answer_len=%d confidence=%s",
                latency, result.conversation_id, len(result.text), result.confidence_level,
            )
            return result

        except Exception as exc:
            latency = time.time() - start
            error_type = type(exc).__name__
            METRIC_NLP_LATENCY.labels(endpoint="chat", status="error").observe(latency)
            METRIC_NLP_ERRORS.labels(error_type=error_type).inc()
            logger.error("NLP failed: %s: %s", error_type, exc)

            return HivamedichatResponse(
                text=(
                    "I'm having trouble connecting to the medical assistant. "
                    "Please try again in a moment."
                ),
                conversation_id=conversation_id,
                error=str(exc),
                metadata={"error_type": error_type},
            )

    def _build_payload(
        self,
        text: str,
        user: VoiceUser,
        conversation_id: Optional[str],
    ) -> dict:
        payload: dict = {
            "message": text,
            "channel": "voice",
            "external_user_id": user.user_id,
        }
        if conversation_id:
            try:
                UUID(conversation_id)
                payload["conversation_id"] = conversation_id
            except ValueError:
                logger.warning("Invalid conversation_id ignored: %s", conversation_id)
        return payload

    async def _call_with_retry(
        self,
        payload: dict,
        session_id: Optional[str],
        slug: str,
    ) -> HivamedichatResponse:
        """POST with exponential backoff; retry on 5xx/network/timeout."""
        # Bug-2 fix: URL now constructed from settings (NLP_SERVICE_URL + NLP_ENDPOINT + slug)
        url = f"{self._base_url}{self.settings.NLP_ENDPOINT}/{slug}"
        last_exc: Optional[Exception] = None

        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                logger.debug("NLP attempt %d/%d: %s", attempt, self.MAX_RETRIES, url)
                response = await self._client.post(
                    url,
                    json=payload,
                    headers={"X-Voice-Session": session_id or "unknown"},
                )

                if 400 <= response.status_code < 500:
                    logger.error("NLP 4xx: %d %s", response.status_code, response.text[:200])
                    return HivamedichatResponse(
                        text=(
                            "I'm sorry, I couldn't process your request. "
                            "Please rephrase and try again."
                        ),
                        error=f"HTTP {response.status_code}",
                        metadata={"status_code": response.status_code},
                    )

                if response.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"Server error {response.status_code}",
                        request=response.request,
                        response=response,
                    )

                response.raise_for_status()
                return self._parse_response(response.json())

            except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.NetworkError) as exc:
                last_exc = exc
                logger.warning("NLP attempt %d failed: %s", attempt, exc)
            except Exception:
                raise

            if attempt < self.MAX_RETRIES:
                await asyncio.sleep(self.BASE_DELAY * (2 ** (attempt - 1)))

        logger.error("NLP failed after %d attempts", self.MAX_RETRIES)
        raise last_exc or RuntimeError("NLP request failed")

    def _parse_response(self, data: dict) -> HivamedichatResponse:
        answer = data.get("answer", "").strip()
        if not answer:
            logger.warning("chatbot_platform returned empty answer")
            answer = "I'm sorry, I don't have an answer for that."

        return HivamedichatResponse(
            text=answer,
            conversation_id=str(data.get("conversation_id")) if data.get("conversation_id") else None,
            confidence_level=data.get("confidence_level", "medium"),
            confidence_score=float(data.get("confidence_score", 0.0)),
            is_grounded=bool(data.get("is_grounded", True)),
            citations=data.get("citations", []),
            metadata={
                "message_id": str(data.get("message_id")),
                "retrieval_time_ms": data.get("retrieval_time_ms"),
                "generation_time_ms": data.get("generation_time_ms"),
            },
        )


class NLPBridgeService:
    """
    Facade over HivamedichatBridge (retained for backward compatibility).
    Adds chatbot_slug pass-through.
    """

    def __init__(self):
        self._hivamedichat: Optional[HivamedichatBridge] = None

    async def initialize(self):
        self._hivamedichat = HivamedichatBridge()
        await self._hivamedichat.initialize()

    async def close(self):
        if self._hivamedichat:
            await self._hivamedichat.close()

    async def process(
        self,
        text: str,
        user: VoiceUser,
        session_context: Optional[dict] = None,
        auth_token: Optional[str] = None,
        chatbot_slug: Optional[str] = None,
    ) -> Any:
        """
        Process text through the chatbot platform.

        Returns a duck-typed object with: .text, .source, .confidence,
        .conversation_id, .error, .display_text, .metadata
        """
        conversation_id = None
        session_id = None

        if session_context:
            conversation_id = session_context.get("conversation_id")
            session_id = session_context.get("session_id")

        result = await self._hivamedichat.send_message(
            text=text,
            user=user,
            conversation_id=conversation_id,
            session_id=session_id,
            chatbot_slug=chatbot_slug,
        )

        return type("NLPResult", (), {
            "text":             result.text,
            "display_text":     None,
            "source":           "chatbot_platform",
            "confidence":       result.confidence_score,
            "conversation_id":  result.conversation_id,
            "error":            result.error,
            "metadata":         result.metadata,
        })()


# ── Global singletons ─────────────────────────────────────────────────────────

_hivamedichat_bridge: Optional[HivamedichatBridge] = None
_nlp_bridge: Optional[NLPBridgeService] = None


async def get_hivamedichat_bridge() -> HivamedichatBridge:
    global _hivamedichat_bridge
    if _hivamedichat_bridge is None:
        _hivamedichat_bridge = HivamedichatBridge()
        await _hivamedichat_bridge.initialize()
    return _hivamedichat_bridge


async def get_nlp_bridge() -> NLPBridgeService:
    global _nlp_bridge
    if _nlp_bridge is None:
        _nlp_bridge = NLPBridgeService()
        await _nlp_bridge.initialize()
    return _nlp_bridge
