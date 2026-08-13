"""
Presents a `Connector`'s `fetch_schema()` as a fabric `Capability` — Phase 2E's "the platform
must automatically understand schemas" requirement, answered by exposing logic that already
exists rather than building anything new (docs/platform/PHASE2.md §8).

Every connector already implements `fetch_schema()` (`app/tools/connectors/base.py`); nothing
today invokes it except internal graph machinery. `universal_sql`'s implementation calls the real,
live `GET /api/v2/platform/schema` route — tables, columns, types, keys, row estimates, cache-first
— so this capability's very first registration turns real, already-running introspection into a
directly-invokable, typed contract.

Deliberately a sibling to `ConnectorCapability`, not a variant of it: they answer different
questions (structure vs. an NL query against the data) and the fabric's own convention is one
capability name per question a caller can ask, not one name that branches on an "action" field.
Shares `ConnectorCapability`'s tenant-translation and connection-type-validation machinery via
direct reuse of the same adapter helpers in `app/fabric/adapters.py`, rather than a second copy.
"""

import logging
import time
from typing import Any

from pydantic import BaseModel, Field

from app.tools.connectors.base import Connector, ConnectorContext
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

logger = logging.getLogger("hiva.fabric.schema_capability")


class SchemaInput(BaseModel):
    """No fields of substance today — `connection_id` is carried by `CapabilityContext`, matching
    `QueryInput`'s own posture. A separate model (rather than reusing `QueryInput`) exists so this
    capability's contract can grow schema-specific options later without touching the query one."""


class SchemaField(BaseModel):
    """A column, plus whatever value-level grounding its connector can honestly supply.

    The profile fields are optional because most connectors describe a live database they must not
    scan to answer "what is the schema?". A connector that already owns its rows (uploads) can and
    should fill them in: a name and a type alone leave a reader free to imagine what the column
    contains, and readers do.
    """

    name: str
    type: str = ""
    description: str = ""
    distinct_count: int | None = None
    profile: str = ""
    values: list[str] = Field(default_factory=list)
    values_truncated: bool = False


class SchemaEntityOut(BaseModel):
    name: str
    description: str | None = None
    fields: list[SchemaField] = Field(default_factory=list)


class SchemaOutput(BaseModel):
    entities: list[SchemaEntityOut] = Field(default_factory=list)
    entity_count: int = 0
    source: str = ""
    raw: dict[str, Any] = Field(
        default_factory=dict,
        description="Connector-specific extras (e.g. db_type, connection_id, or the tenant's raw "
        "registered REST endpoints) — opaque here by design, same as SchemaDescriptor.raw.",
    )


class SchemaCapability:
    """Wraps one `Connector`'s `fetch_schema()`. Constructed per registration, exactly like
    `ConnectorCapability`, so the same connector instance backs both the query and schema
    capabilities for a given source — one connection pool, one credential cache."""

    def __init__(
        self,
        connector: Connector,
        *,
        name: str,
        title: str,
        description: str,
        category: str = "data",
        version: str = "1.0.0",
        stability: Stability = Stability.BETA,
        required_roles: list[str] | None = None,
        tags: list[str] | None = None,
        domain: CapabilityDomain | None = None,
        supported_healthcare_domains: list[str] | None = None,
        documentation: str | None = None,
    ) -> None:
        self._connector = connector
        self.descriptor = CapabilityDescriptor(
            name=name,
            version=version,
            title=title,
            description=description,
            category=category,
            stability=stability,
            permissions=CapabilityPermissions(
                required_roles=required_roles or [],
                mutating=False,
                requires_approval=False,
                timeout_seconds=30.0,
            ),
            tags=tags or [connector.connector_type, "schema"],
            owner="hiva-orchestrator",
            domain=domain,
            supported_healthcare_domains=supported_healthcare_domains or [],
            documentation=documentation,
            supported_connector_types=[connector.connector_type],
            input_model=SchemaInput,
            output_model=SchemaOutput,
        )

    @property
    def connector_type(self) -> str:
        return self._connector.connector_type

    async def _connector_context(self, ctx: CapabilityContext) -> ConnectorContext:
        """Identical translation to `ConnectorCapability._connector_context` — same tenant-id
        bridge, same connection-type validation. Imported rather than re-implemented so the two
        capability kinds can never drift on what "this tenant's default connection" means."""
        from app.fabric.adapters import resolve_connection_type, resolve_internal_tenant_id

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        if internal_tenant_id is None:
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service, so it has no "
                f"connections to invoke {self.descriptor.name} against.",
                tenant_id=ctx.tenant_id,
            )

        if ctx.connection_id:
            actual_type = await resolve_connection_type(ctx.connection_id)
            if actual_type is not None and actual_type != self.connector_type:
                raise InvalidCapabilityInput(
                    f"Connection {ctx.connection_id!r} is a {actual_type!r} connection, but "
                    f"{self.descriptor.name!r} only supports {self.descriptor.supported_connector_types!r}.",
                    connection_id=ctx.connection_id,
                    actual_connector_type=actual_type,
                    supported_connector_types=self.descriptor.supported_connector_types,
                )

        return ConnectorContext(
            tenant_id=internal_tenant_id,
            connection_id=ctx.connection_id,
            user_bearer_token=ctx.bearer_token,
        )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        started = time.monotonic()
        connector_ctx = await self._connector_context(ctx)

        try:
            descriptor = await self._connector.fetch_schema(connector_ctx)
        except Exception as exc:
            logger.exception(
                "Connector %s failed to fetch schema for tenant %s", self.connector_type, ctx.tenant_id
            )
            raise CapabilityUnavailable(
                f"The {self.connector_type} connector could not be reached: {exc}",
                connector_type=self.connector_type,
            ) from exc

        output = SchemaOutput(
            entities=[
                SchemaEntityOut(
                    name=e.name,
                    description=e.description,
                    fields=[SchemaField.model_validate(f) for f in e.fields],
                )
                for e in descriptor.entities
            ],
            entity_count=len(descriptor.entities),
            source=descriptor.connector_type,
            raw=descriptor.raw,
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
        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail=(
                f"Connector {self.connector_type!r} is registered. Per-tenant schema fetch is "
                "not checked here (it requires tenant credentials) and is verified on each "
                "invocation."
            ),
            upstream={self.connector_type: "registered"},
        )
