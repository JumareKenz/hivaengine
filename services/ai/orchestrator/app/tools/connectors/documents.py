"""
The documents/attachments data source — wraps chatbot_platform's RAG engine
(app/tools/internal/chatbot_platform_client.py) rather than reimplementing retrieval, chunking,
or citation logic here. A tenant's document corpus is scoped to one chatbot_platform "chatbot"
(config.chatbot_slug on the `connections` row), matching how that platform actually organizes
documents — per-chatbot, not per-org — confirmed by direct inspection of rag_engine.query_chatbot's
signature.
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
from app.tools.internal.chatbot_platform_client import get_chatbot_platform_client


class DocumentsConnector:
    connector_type: ClassVar[str] = "documents"

    def __init__(self, credential_resolver: ConnectionCredentialResolver | None = None) -> None:
        self._client = get_chatbot_platform_client()
        self._credentials = credential_resolver or ConnectionCredentialResolver(connector_type="documents")

    async def _slug(self, ctx: ConnectorContext) -> str:
        resolved = await self._credentials.resolve(ctx.tenant_id)
        slug = resolved.config.get("chatbot_slug")
        if not slug:
            raise RuntimeError(
                "This tenant's documents connection is missing 'chatbot_slug' in its config."
            )
        return slug

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        # No document-listing endpoint exists at chatbot_platform's public API layer (only the
        # chat route and this config route) — best-effort: surface what identifies the corpus
        # (name/welcome message) rather than fabricate a document list that isn't available.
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
