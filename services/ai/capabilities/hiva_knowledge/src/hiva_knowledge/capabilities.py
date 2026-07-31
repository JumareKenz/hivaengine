"""
knowledge.answer — Phase 2C's one honestly-shippable capability (PHASE2.md §6).

A fully-typed projection of chatbot_platform's chat route, preserving fields the existing
`research.query`/`ConnectorCapability` adapter drops into a generic shape: `is_grounded`,
`confidence_level`, per-citation scores, and retrieval/generation timing split. Same credential
as `research.query` (`documents` connection: `chatbot_slug` in config, no secret) — a tenant
configured for one is immediately entitled to the other, because they call the same upstream data.

No retrieval or generation logic lives here. This package types and passes through what
chatbot_platform already computes.
"""

import time
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)
from shared.fabric.ports import SecretResolver

from hiva_knowledge.upstream import ChatUpstream, UpstreamStatusError, UpstreamUnreachable

OWNER = "hiva-knowledge"
CREDENTIAL_KEY = "documents"
MARKETPLACE_DOMAIN = CapabilityDomain.KNOWLEDGE_INTELLIGENCE
DOCUMENTATION = "docs/platform/PHASE2.md §6 (Phase 2C — Knowledge Intelligence)"
HEALTHCARE_DOMAINS = ["clinical_knowledge_management"]
"""Deliberately identical to the `documents` connector's — see module docstring."""


class Citation(BaseModel):
    document_id: str
    filename: str
    chunk_index: int
    content_preview: str
    score: float


class AnswerInput(BaseModel):
    question: str = Field(min_length=1, description="A natural-language question about the tenant's document corpus.")
    conversation_id: str | None = Field(
        default=None,
        description="Continue a prior conversation for multi-turn context. Omit to start a new one.",
    )
    connection_id: str | None = Field(
        default=None,
        description="Which of the org's registered document connections to query. Defaults to "
        "the org's configured default.",
    )


class AnswerOutput(BaseModel):
    answer: str
    confidence_level: str = Field(description="One of HIGH | MEDIUM | LOW | NONE.")
    confidence_score: float
    is_grounded: bool = Field(
        description="Whether the answer is actually supported by retrieved document chunks — "
        "false means the model answered without grounding evidence. Always check this before "
        "treating `answer` as authoritative; the capability does not filter ungrounded answers "
        "out, since a caller may legitimately want to see (and flag) them."
    )
    citations: list[Citation] = Field(default_factory=list)
    retrieval_time_ms: int
    generation_time_ms: int
    conversation_id: str
    message_id: str
    agent: dict[str, Any] | None = Field(
        default=None,
        description="Present when chatbot_platform's clinical dialogue agent handled the turn "
        "instead of plain RAG (mode/phase/confidence/danger_signs/etc). Passed through verbatim "
        "and untyped here — it belongs to that agent's own contract, not this capability's.",
    )


class KnowledgeAnswerCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="knowledge.answer",
        version="0.1.0",
        title="Answer a question from the tenant's knowledge base",
        description=(
            "Retrieval-augmented answer to a natural-language question over the tenant's "
            "document corpus, with typed citations (document, chunk, score), a grounding flag, "
            "and a confidence level. Supports multi-turn continuation via conversation_id. "
            "Read-only."
        ),
        category="knowledge",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            mutating=False,
            requires_approval=False,
            timeout_seconds=60.0,
        ),
        tags=["knowledge", "rag", "retrieval", "citations"],
        owner=OWNER,
        domain=MARKETPLACE_DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=AnswerInput,
        output_model=AnswerOutput,
    )

    def __init__(self, secrets: SecretResolver, upstream: ChatUpstream) -> None:
        self._secrets = secrets
        self._upstream = upstream

    async def _slug(self, ctx: CapabilityContext) -> str:
        resolved = await self._secrets.resolve(ctx.tenant_id, CREDENTIAL_KEY)
        slug = resolved.config.get("chatbot_slug")
        if not slug:
            raise PermissionDenied(
                "This tenant has no documents connection configured. Register one via "
                "POST /api/v2/connections with connector_type='documents' and a chatbot_slug in "
                "its config.",
                tenant_id=ctx.tenant_id,
            )
        return slug

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = AnswerInput.model_validate(request.payload)
        slug = await self._slug(ctx)
        started = time.monotonic()

        try:
            response = await self._upstream.chat(
                slug=slug, message=parsed.question, conversation_id=parsed.conversation_id
            )
        except UpstreamStatusError as exc:
            raise _translate(exc) from exc
        except UpstreamUnreachable as exc:
            raise CapabilityUnavailable(
                f"chatbot_platform could not be reached to answer the question: {exc}",
                upstream="chatbot_platform",
            ) from exc

        output = AnswerOutput(
            answer=response["answer"],
            confidence_level=response["confidence_level"],
            confidence_score=response["confidence_score"],
            is_grounded=response["is_grounded"],
            citations=[Citation.model_validate(c) for c in response.get("citations") or []],
            retrieval_time_ms=response["retrieval_time_ms"],
            generation_time_ms=response["generation_time_ms"],
            conversation_id=str(response["conversation_id"]),
            message_id=str(response["message_id"]),
            agent=response.get("agent"),
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        ok, detail = await self._upstream.probe_health()
        return CapabilityHealth(
            status=HealthStatus.HEALTHY if ok else HealthStatus.UNHEALTHY,
            detail=detail,
            upstream={"chatbot_platform": "healthy" if ok else "unreachable"},
        )


def _translate(exc: UpstreamStatusError) -> Exception:
    status = exc.status_code
    if status == 404:
        return InvalidCapabilityInput(
            "The configured chatbot slug was not found by chatbot_platform."
        )
    if status == 400:
        return InvalidCapabilityInput(f"The question was rejected: {exc.body_preview}")
    if status == 429:
        return CapabilityUnavailable(
            "chatbot_platform rate-limited the request.", upstream="chatbot_platform"
        )
    return CapabilityUnavailable(
        f"chatbot_platform returned an unexpected status {status}.", upstream="chatbot_platform"
    )


def build_capabilities(
    secrets: SecretResolver, *, chatbot_platform_base_url: str
) -> list[KnowledgeAnswerCapability]:
    upstream = ChatUpstream(chatbot_platform_base_url)
    return [KnowledgeAnswerCapability(secrets=secrets, upstream=upstream)]
