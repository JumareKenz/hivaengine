"""
The documents/attachments data source — wraps chatbot_platform's RAG engine
(app/tools/internal/chatbot_platform_client.py) rather than reimplementing retrieval, chunking,
or citation logic here. A tenant's document corpus is scoped to one chatbot_platform "chatbot"
(config.chatbot_slug on the `connections` row), matching how that platform actually organizes
documents — per-chatbot, not per-org — confirmed by direct inspection of rag_engine.query_chatbot's
signature.

`query`/`fetch_schema`/`test_connection` only ever need `config.chatbot_slug` — they call
chatbot_platform's deliberately-unauthenticated public chat route. `list_documents` is different:
it calls chatbot_platform's real, org-admin-gated document-management routes, so it additionally
requires the connection's `secret` to hold a real chatbot_platform org API key — a tenant who only
ever wants query/schema never has to configure one.
"""

from typing import ClassVar

from app.tools.connectors.base import (
    Connector,
    ConnectorContext,
    ConnectorQueryResult,
    SchemaDescriptor,
    SchemaEntity,
)
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver
from app.tools.internal.chatbot_platform_client import DocumentSummary, get_chatbot_platform_client


class DocumentsConnector:
    connector_type: ClassVar[str] = "documents"

    def __init__(self, credential_resolver: ConnectionCredentialResolver | None = None) -> None:
        self._client = get_chatbot_platform_client()
        self._credentials = credential_resolver or ConnectionCredentialResolver(connector_type="documents")

    async def _slug(self, ctx: ConnectorContext) -> str:
        resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
        slug = resolved.config.get("chatbot_slug")
        if not slug:
            raise RuntimeError(
                "This tenant's documents connection is missing 'chatbot_slug' in its config."
            )
        return slug

    async def list_documents(self, ctx: ConnectorContext) -> list[DocumentSummary]:
        """A real document inventory — the honest gap `fetch_schema`'s own docstring used to name
        (best-effort corpus identity, never an actual file list) is closed here specifically,
        not by changing what `fetch_schema` promises, since research.schema's existing contract
        (and its tests) is exactly "identity, not inventory" and stays that way."""
        resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
        slug = resolved.config.get("chatbot_slug")
        if not slug:
            raise RuntimeError(
                "This tenant's documents connection is missing 'chatbot_slug' in its config."
            )
        if not resolved.secret:
            raise RuntimeError(
                "This tenant's documents connection has no API key configured. Listing real "
                "documents requires chatbot_platform's org-admin-authenticated document "
                "management routes, unlike querying — set 'secret' on the connection to a real "
                "chatbot_platform org API key to enable this."
            )
        return await self._client.list_documents(org_api_key=resolved.secret, slug=slug)

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        # Best-effort corpus identity (name/welcome message) via the public chat-config route —
        # for a real, per-file document inventory, see list_documents above, which needs a real
        # org API key this route does not.
        slug = await self._slug(ctx)
        config = await self._client.get_config(slug=slug)
        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=[
                SchemaEntity(
                    name=config.name,
                    description=f"Document corpus for chatbot '{config.slug}'. {config.welcome_message}".strip(),
                )
            ],
            raw={"slug": config.slug},
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        try:
            slug = await self._slug(ctx)
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(success=False, source="chatbot_platform.rag_engine", error=str(exc))

        try:
            result = await self._client.chat(slug=slug, message=natural_language_query)
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(success=False, source="chatbot_platform.rag_engine", error=str(exc))

        return ConnectorQueryResult(
            success=True,
            answer=result.answer,
            data=[c.model_dump(mode="json") for c in result.citations] or None,
            row_count=len(result.citations),
            explanation="grounded in retrieved document chunks" if result.is_grounded else "not grounded",
            confidence=result.confidence_score,
            execution_ms=result.retrieval_time_ms + result.generation_time_ms,
            source="chatbot_platform.rag_engine",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        try:
            slug = await self._slug(ctx)
            await self._client.get_config(slug=slug)
            return True
        except Exception:
            return False
