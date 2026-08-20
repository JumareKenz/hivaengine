"""
`research.list_documents` — a real document inventory (filenames, status, size), closing a real,
previously-flagged gap: asking "what documents do we have on file" through chat could only ever
report the corpus's own identity (name/description via `research.schema`), never an actual file
list, because chatbot_platform's public chat-config route has no listing endpoint. This capability
reaches chatbot_platform's real org-admin-gated document-management routes instead — the same
posture `HivaTraceCapability`/`vet_claim` already takes for Claimify: a real chatbot_platform org API
key, resolved from the tenant's own connection, not a platform-wide credential.

A standalone capability (not the generic `ConnectorCapability`/`SchemaCapability` wrapping every
other connector-backed capability): those two only ever call a `Connector`'s `query`/`fetch_schema`,
and `list_documents` is documents-specific — no other connector has an equivalent method, so it
doesn't belong in the shared `Connector` protocol either. Still built directly over
`DocumentsConnector`, reusing the SAME connector instance (and its credential cache) the
`research.query`/`research.schema` capabilities already use — one connection pool, not two.
"""

import time
from typing import ClassVar

from pydantic import BaseModel, Field

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.documents import DocumentsConnector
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
    PermissionDenied,
    Stability,
)


class ListDocumentsInput(BaseModel):
    """No fields of substance today — `connection_id` is carried by `CapabilityContext`, matching
    every other connector-backed capability's own posture."""


class DocumentSummaryOut(BaseModel):
    document_id: str
    filename: str
    content_type: str
    file_size: int
    status: str
    error_message: str | None = None
    chunk_count: int
    page_count: int | None = None


class ListDocumentsOutput(BaseModel):
    documents: list[DocumentSummaryOut] = Field(default_factory=list)
    count: int = 0


class ListDocumentsCapability:
    def __init__(self, connector: DocumentsConnector | None = None) -> None:
        self._connector = connector or DocumentsConnector()
        self.descriptor = CapabilityDescriptor(
            name="research.list_documents",
            version="0.1.0",
            title="List uploaded documents",
            description=(
                "Real inventory of the tenant's uploaded document corpus — filename, type, size, "
                "processing status, and chunk count for each file. Distinct from research.schema, "
                "which only reports the corpus's own identity, not a file list. Requires the "
                "tenant's documents connection to carry a real chatbot_platform org API key."
            ),
            category="research",
            stability=Stability.EXPERIMENTAL,
            permissions=CapabilityPermissions(
                required_roles=[],
                mutating=False,
                requires_approval=False,
            ),
            tags=["documents", "research", "inventory"],
            owner="hiva-orchestrator",
            domain=CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
            supported_healthcare_domains=["clinical_knowledge_management"],
            documentation="docs/platform/PHASE2.md §6 (Phase 2C — Knowledge Intelligence)",
            supported_connector_types=["documents"],
            input_model=ListDocumentsInput,
            output_model=ListDocumentsOutput,
        )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        ListDocumentsInput.model_validate(request.payload)
        started = time.monotonic()

        from app.fabric.adapters import resolve_internal_tenant_id

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        if internal_tenant_id is None:
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service, so it has no "
                f"connections to invoke {self.descriptor.name} against.",
                tenant_id=ctx.tenant_id,
            )

        connector_ctx = ConnectorContext(
            tenant_id=internal_tenant_id, connection_id=ctx.connection_id, user_bearer_token=ctx.bearer_token
        )

        try:
            documents = await self._connector.list_documents(connector_ctx)
        except Exception as exc:
            # Same "a transport/config failure is a 503, not a 500" posture ConnectorCapability
            # already takes — a missing API key or an unreachable chatbot_platform is "this
            # capability can't serve right now," not a bug in the request.
            return CapabilityResult(
                success=False,
                capability=self.descriptor.name,
                version=self.descriptor.version,
                error=CapabilityUnavailable(str(exc)).to_info(),
                execution_ms=int((time.monotonic() - started) * 1000),
                correlation_id=ctx.correlation_id,
            )

        output = ListDocumentsOutput(
            documents=[
                DocumentSummaryOut(
                    document_id=str(d.id),
                    filename=d.filename,
                    content_type=d.content_type,
                    file_size=d.file_size,
                    status=str(d.status),
                    error_message=d.error_message,
                    chunk_count=d.chunk_count,
                    page_count=d.page_count,
                )
                for d in documents
            ],
            count=len(documents),
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(mode="json"),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail="Connector 'documents' is registered. Per-tenant reachability (including "
            "whether an API key is configured) is verified on each invocation.",
            upstream={"documents": "registered"},
        )


def build_capabilities(connector: DocumentsConnector | None = None) -> list[ListDocumentsCapability]:
    return [ListDocumentsCapability(connector)]
