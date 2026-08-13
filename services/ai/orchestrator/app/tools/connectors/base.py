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
    session_key: str | None = None
    """Identifies whose analysis namespace this request belongs to, for connectors that keep
    named intermediate results between turns (see `app/core/dataset_session.py`). Optional and
    additive: a connector that has no notion of session state ignores it, and a caller that
    cannot supply one leaves it None, which simply means no saved results are in scope."""
    user_bearer_token: str | None = None  # forwarded for connectors whose backend authorizes
    # per-user rather than per-service (see tools/internal/http_client.py header selection)


class SchemaEntity(BaseModel):
    """One queryable "thing" in the connected system — a SQL table, a DHIS2 dataset, a FHIR
    resource type, a CSV sheet. Deliberately loose so it doesn't encode assumptions about what
    kind of system it's describing: `fields` carries names+types+descriptions at minimum, plus
    whatever value-level grounding a connector can honestly supply (cardinality, real distinct
    values, numeric statistics — see `app/core/dataset_profile.py` for the uploads case). The
    value type is `Any` rather than `str` for exactly that reason; a string-only mapping would
    force a connector that knows its own data to flatten counts and lists back into prose."""

    name: str
    description: str | None = None
    fields: list[dict[str, Any]] = Field(default_factory=list)  # [{"name":..., "type":..., ...}]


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
