"""
The one abstraction that makes the Data Agent domain-agnostic (blueprint 01-current-state-
assessment.md weakness 5: "DHIS2 hardcoded, not connector-abstracted").

Nothing in this file, in Tool, or in the Data Agent knows what a "facility" or an "indicator"
is. A connector implementation translates between "a natural-language question" and "a concrete
query against one specific system" — DHIS2 analytics semantics live entirely inside
connectors/dhis2.py; an arbitrary customer Postgres/MySQL schema is handled by
connectors/universal_sql.py. Both satisfy the exact same interface, so the graph can route a
data question to "whichever connector this tenant has configured" without ever branching on
sector.
"""

from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, Field


class ConnectorContext(BaseModel):
    """Everything a connector needs to act on behalf of one request. No domain fields."""

    tenant_id: str
    connection_id: str | None = None  # None => connector/service picks the tenant's default
    user_bearer_token: str | None = None  # forwarded for connectors whose backend authorizes
    # per-user rather than per-service (see tools/internal/http_client.py header selection)


class SchemaEntity(BaseModel):
    """One queryable "thing" in the connected system — a SQL table, a DHIS2 dataset, a FHIR
    resource type, a CSV sheet. Deliberately loose (`fields` is just names+types+descriptions)
    so it doesn't encode assumptions about what kind of system it's describing."""

    name: str
    description: str | None = None
    fields: list[dict[str, str]] = Field(default_factory=list)  # [{"name":..., "type":..., "description":...}]


class SchemaDescriptor(BaseModel):
    connector_type: str
    entities: list[SchemaEntity] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)  # connector-specific extras, opaque here


class ConnectorQueryResult(BaseModel):
    success: bool
    answer: str | None = None
    data: list[dict[str, Any]] | None = None
    row_count: int = 0
    query_used: str | None = None  # SQL text, DHIS2 analytics params, etc. — connector-specific,
    # kept as an opaque string for audit/display, never parsed by the caller
    explanation: str | None = None
    confidence: float = 0.0
    execution_ms: int | None = None
    source: str = ""
    error: str | None = None


class Connector(Protocol):
    """Every data source a tenant can connect implements this. The Data Agent (and the
    Tool Registry) only ever talks to this interface."""

    connector_type: ClassVar[str]

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor: ...

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult: ...

    async def test_connection(self, ctx: ConnectorContext) -> bool: ...
