"""
Blueprint 03-agent-orchestration.md §3.3: agents never call HTTP endpoints or DB connections
directly, only tools bound through this registry. Phase A registers exactly one tool
(`query_data`), backed by a ConnectorRegistry so adding a new data source later — FHIR, a CSV
upload, a second SQL dialect — is "write a Connector, register it," never a change to the Data
Agent or this registry's shape.
"""

from typing import Any, Protocol

from pydantic import BaseModel

from app.core.graph_state import UserContext
from app.tools.connectors.base import Connector, ConnectorContext, ConnectorQueryResult
from app.tools.connectors.dhis2 import Dhis2Connector
from app.tools.connectors.documents import DocumentsConnector
from app.tools.connectors.fhir import FhirConnector
from app.tools.connectors.phi_redacting import PhiRedactingConnector
from app.tools.connectors.pubmed import PubmedConnector
from app.tools.connectors.reporting import ReportingConnector
from app.tools.connectors.rest_api import RestApiConnector
from app.tools.connectors.tabular import TabularConnector
from app.tools.connectors.universal_sql import UniversalSqlConnector


class ToolContext(BaseModel):
    tenant_id: str
    user: UserContext
    connection_id: str | None = None
    connector_type: str | None = None  # explicit hint; None => registry default


class Tool(Protocol):
    name: str
    description: str
    requires_approval: bool

    async def call(self, input: dict[str, Any], ctx: ToolContext) -> BaseModel: ...


class ConnectorRegistry:
    def __init__(self) -> None:
        self._connectors: dict[str, Connector] = {}

    def register(self, connector: Connector) -> None:
        self._connectors[connector.connector_type] = connector

    def get(self, connector_type: str) -> Connector:
        if connector_type not in self._connectors:
            raise KeyError(
                f"No connector registered for type={connector_type!r}. "
                f"Available: {sorted(self._connectors)}"
            )
        return self._connectors[connector_type]

    def default(self) -> Connector:
        """The domain-agnostic default every tenant can use without extra configuration."""
        return self.get("universal_sql")

    def list_types(self) -> list[str]:
        return sorted(self._connectors)


def build_default_connector_registry() -> ConnectorRegistry:
    """Structured-data connectors are wrapped in `PhiRedactingConnector` here, not in either of
    their two independent callers (`QueryDataTool`/the conversational graph, and
    `ConnectorCapability`/the capability API) — see ADR-011. `documents` (unstructured RAG text),
    `reporting` (renders already-answered content), and `pubmed` (public literature, no tenant
    PHI) are deliberately not wrapped; ADR-011 states why.
    """
    registry = ConnectorRegistry()
    registry.register(PhiRedactingConnector(UniversalSqlConnector()))
    registry.register(PhiRedactingConnector(Dhis2Connector()))
    registry.register(PhiRedactingConnector(RestApiConnector()))
    registry.register(DocumentsConnector())
    registry.register(ReportingConnector())
    registry.register(PhiRedactingConnector(FhirConnector()))
    registry.register(PubmedConnector())
    registry.register(PhiRedactingConnector(TabularConnector()))
    return registry


class QueryDataInput(BaseModel):
    question: str


class QueryDataOutput(BaseModel):
    result: ConnectorQueryResult
    connector_type: str


class QueryDataTool:
    """The only tool the Data Agent calls in Phase A. Which connector actually answers the
    question is resolved per-request (explicit hint, else tenant default) — never hardcoded."""

    name = "query_data"
    description = (
        "Answer a natural-language question against the tenant's connected data source "
        "(any SQL database by default, or DHIS2 if the tenant has that connector configured "
        "and the request supplies a DHIS2 connection_id)."
    )
    requires_approval = False  # read-only

    def __init__(self, connectors: ConnectorRegistry) -> None:
        self._connectors = connectors

    async def call(self, input: dict[str, Any], ctx: ToolContext) -> QueryDataOutput:
        parsed = QueryDataInput.model_validate(input)
        connector = (
            self._connectors.get(ctx.connector_type) if ctx.connector_type else self._connectors.default()
        )
        connector_ctx = ConnectorContext(
            tenant_id=ctx.tenant_id,
            connection_id=ctx.connection_id,
            # Per user AND per tenant: an analyst's saved results are their own, and must not leak
            # across tenants even for the same user id.
            session_key=f"{ctx.tenant_id}:{ctx.user.user_id}",
            user_bearer_token=ctx.user.bearer_token,
        )
        result = await connector.query(parsed.question, connector_ctx)
        return QueryDataOutput(result=result, connector_type=connector.connector_type)


class ToolRegistry:
    def __init__(self, connectors: ConnectorRegistry) -> None:
        self.connectors = connectors
        self._tools: dict[str, Tool] = {}
        self.register(QueryDataTool(connectors))

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise KeyError(f"No tool registered with name={name!r}. Available: {sorted(self._tools)}")
        return self._tools[name]

    def list_tools(self) -> list[str]:
        return sorted(self._tools)


_tool_registry: ToolRegistry | None = None


def get_tool_registry() -> ToolRegistry:
    global _tool_registry
    if _tool_registry is None:
        _tool_registry = ToolRegistry(build_default_connector_registry())
    return _tool_registry
