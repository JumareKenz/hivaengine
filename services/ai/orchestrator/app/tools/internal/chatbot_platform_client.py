"""
Thin HTTP client over chatbot_platform's existing routes: the public chat route
(app/api/v1/query.py: `POST /chat/{slug}`, `GET /chat/{slug}/config`) — confirmed by direct
inspection to be the only HTTP-reachable wrapper around `rag_engine.query_chatbot()`; that function
itself takes a live DB session/ORM Chatbot row/Redis client, so it can't be called any other way
from a separate service — and the org-admin-authenticated chatbot/document management routes
(app/api/v1/chatbots.py, app/api/v1/documents.py), reached the same way `vet_claim` already reaches
`/api/v1/vetting/claim`: `X-API-Key` -> chatbot_platform's own `get_current_org`.

The chat/config route is deliberately unauthenticated (identified only by chatbot slug — "no auth"
per its own module docstring, since it's built for public website-widget embeds). Calling it from
the orchestrator is not a security downgrade: the slug is the entire access control chatbot_platform
already applies to this data, so a per-tenant `connections` row storing that slug (rather than a
credential) is the honest reflection of what's actually being gated on for THAT route.

`list_documents`, by contrast, calls org-admin-gated routes (listing a tenant's real document
inventory is a materially more sensitive read than answering one grounded question against it) —
so it requires the tenant's `documents` connection to carry a real chatbot_platform org API key as
its `secret`, same as `vet_claim` requires one for Claimify. A tenant who only ever wants
research.query/research.schema never needs to configure one; only document.inventory needs it.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from typing import Any

from app.core.config import settings
from app.tools.internal.http_client import new_client, platform_api_key_headers


class Citation(BaseModel):
    document_id: UUID
    filename: str
    chunk_index: int
    content_preview: str
    score: float


class ChatbotChatResponse(BaseModel):
    """Mirrors chatbot_platform.app.schemas.conversation.ChatResponse field-for-field."""

    conversation_id: UUID
    message_id: UUID
    answer: str
    confidence_level: str
    confidence_score: float
    is_grounded: bool
    citations: list[Citation] = []
    retrieval_time_ms: int
    generation_time_ms: int


class ChatbotPublicConfig(BaseModel):
    name: str
    slug: str
    welcome_message: str
    brand_color: str


class DocumentSummary(BaseModel):
    """Mirrors chatbot_platform.app.schemas.document.DocumentResponse, minus `file_hash`
    (an internal dedup key, not user-relevant) — `error_message` is kept, since "why did this one
    fail" is exactly what a real inventory should be able to answer."""

    id: UUID
    filename: str
    content_type: str
    file_size: int
    status: str
    error_message: str | None = None
    chunk_count: int
    page_count: int | None = None
    created_at: datetime


class ChatbotPlatformClient:
    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = base_url or settings.CHATBOT_PLATFORM_BASE_URL

    async def chat(
        self,
        *,
        slug: str,
        message: str,
        conversation_id: str | None = None,
        channel: str = "orchestrator",
    ) -> ChatbotChatResponse:
        payload = {"message": message, "conversation_id": conversation_id, "channel": channel}
        async with new_client(self._base_url) as client:
            # Mount path is /api/v1/chat/{slug}, not /chat/{slug} — query.py's router carries its
            # own "/chat" prefix, nested under api/v1/router.py's api_router "/api/v1" prefix.
            # Confirmed against the live router include, not assumed from the router file alone.
            resp = await client.post(f"/api/v1/chat/{slug}", json=payload)
            resp.raise_for_status()
            return ChatbotChatResponse.model_validate(resp.json())

    async def get_config(self, *, slug: str) -> ChatbotPublicConfig:
        async with new_client(self._base_url) as client:
            resp = await client.get(f"/api/v1/chat/{slug}/config")
            resp.raise_for_status()
            return ChatbotPublicConfig.model_validate(resp.json())

    async def vet_claim(
        self,
        *,
        api_key: str,
        claim_id: str,
        connection_id: str | None = None,
        include_ai_recommendation: bool = True,
        checks: list[str] | None = None,
    ) -> dict[str, Any]:
        """Calls chatbot_platform's existing claims-vetting route (HivaTrace).

        Mount path confirmed against the live include chain, per this module's convention of never
        assuming one: `app/api/v1/vetting.py` declares `APIRouter(prefix="/vetting")`, and
        `app/api/v1/router.py:42` includes it into an `api_router` carrying `prefix="/api/v1"` —
        so the full path is `/api/v1/vetting/claim`.

        Authenticated with the tenant's own chatbot_platform org API key (`X-API-Key` ->
        `get_current_org`, which hashes it against the `api_keys` table). That is the same
        org-scoped platform-key pattern `platform_api_key_headers` already exists for, and it means
        vetting stays scoped to the org that owns the claim — the orchestrator never gains blanket
        access to every org's claims.

        The response is returned as a plain dict rather than a mirrored Pydantic model: it is a deep
        structure (checks, claim summary with nested service lines, AI recommendation, metadata) that
        chatbot_platform already validates on the way out via `VetClaimResponse`. Restating all of it
        here would create a second definition to keep in sync, and any drift would surface as a
        confusing validation error in the orchestrator rather than as the upstream change it is. The
        capability declares the shape it actually promises callers (see app/fabric/hivatrace.py).
        """
        payload: dict[str, Any] = {
            "claim_id": claim_id,
            "options": {"include_ai_recommendation": include_ai_recommendation},
        }
        if connection_id:
            payload["connection_id"] = connection_id
        if checks:
            payload["options"]["checks"] = checks

        async with new_client(self._base_url) as client:
            resp = await client.post(
                "/api/v1/vetting/claim", json=payload, headers=platform_api_key_headers(api_key)
            )
            resp.raise_for_status()
            return resp.json()

    async def list_documents(self, *, org_api_key: str, slug: str) -> list[DocumentSummary]:
        """A real document inventory — closes the gap `documents.py`'s own `fetch_schema` docstring
        names ("no document-listing endpoint exists at chatbot_platform's public API layer" — true
        of the PUBLIC layer `research.query`/`research.schema` use, not of chatbot_platform as a
        whole, which has real list/get/delete/reprocess document management routes gated behind
        org-admin auth).

        `GET /api/v1/chatbots` has no slug filter (confirmed by reading app/api/v1/chatbots.py's
        `list_chatbots` — only a `status` filter exists), so this pages through the org's own
        chatbots to find the one matching `slug`. For THAT lookup, `page_size=100` is not a
        heuristic bound: a chatbot's own `max_chatbots` field is itself capped at 100 at creation
        time (the quota check in `create_chatbot` + `OrganizationCreate.max_chatbots`'s own
        `le=100`), so one page is provably exhaustive. The DOCUMENT list itself has no such cap —
        `page_size=100` there is a real, generous bound (matching this codebase's other
        "bound generously" caps), not a provable exhaustiveness guarantee for a corpus with more
        than 100 files.
        """
        headers = platform_api_key_headers(org_api_key)
        async with new_client(self._base_url) as client:
            chatbots_resp = await client.get("/api/v1/chatbots", headers=headers, params={"page_size": 100})
            chatbots_resp.raise_for_status()
            chatbot = next(
                (c for c in chatbots_resp.json()["items"] if c["slug"] == slug), None
            )
            if chatbot is None:
                raise RuntimeError(f"No chatbot with slug={slug!r} found for this org.")

            docs_resp = await client.get(
                f"/api/v1/chatbots/{chatbot['id']}/documents", headers=headers, params={"page_size": 100}
            )
            docs_resp.raise_for_status()
            return [DocumentSummary.model_validate(d) for d in docs_resp.json()["items"]]


_chatbot_platform_client: ChatbotPlatformClient | None = None


def get_chatbot_platform_client() -> ChatbotPlatformClient:
    global _chatbot_platform_client
    if _chatbot_platform_client is None:
        _chatbot_platform_client = ChatbotPlatformClient()
    return _chatbot_platform_client
