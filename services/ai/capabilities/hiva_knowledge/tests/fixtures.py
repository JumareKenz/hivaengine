"""Canned upstream responses shaped exactly like chatbot_platform's ChatResponse (verified
against app/schemas/conversation.py, see capabilities.py's module docstring)."""

from typing import Any

from shared.fabric.ports import ResolvedSecret

from hiva_knowledge.upstream import ChatUpstream, UpstreamStatusError


def chat_response(
    *,
    answer: str = "The tariff for service 42 is 1000.",
    confidence_level: str = "HIGH",
    confidence_score: float = 0.91,
    is_grounded: bool = True,
    citations: list[dict[str, Any]] | None = None,
    agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "conversation_id": "c0000000-0000-0000-0000-000000000001",
        "message_id": "m0000000-0000-0000-0000-000000000001",
        "answer": answer,
        "confidence_level": confidence_level,
        "confidence_score": confidence_score,
        "is_grounded": is_grounded,
        "citations": citations
        if citations is not None
        else [
            {
                "document_id": "d0000000-0000-0000-0000-000000000001",
                "filename": "tariff_schedule.pdf",
                "chunk_index": 3,
                "content_preview": "Service 42 ... 1000 ...",
                "score": 0.87,
            }
        ],
        "retrieval_time_ms": 120,
        "generation_time_ms": 430,
        "agent": agent,
    }


class FakeUpstream(ChatUpstream):
    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None):
        super().__init__("http://fake-upstream:0")
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def chat(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    async def probe_health(self) -> tuple[bool, str]:
        return True, "fake upstream"


class FakeSecrets:
    def __init__(self, slug: str | None = "acme-clinic"):
        self._slug = slug
        self.requests: list[tuple[str, str]] = []

    async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
        self.requests.append((tenant_id, key))
        config = {"chatbot_slug": self._slug} if self._slug else {}
        return ResolvedSecret(secret=None, config=config)


def status_error(code: int) -> UpstreamStatusError:
    return UpstreamStatusError(code, "synthetic upstream error body")
