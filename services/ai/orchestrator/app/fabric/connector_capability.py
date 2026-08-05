"""
Presents any existing `Connector` as a fabric `Capability` — the adapter that makes the new
capability surface real without rewriting a line of the connector layer.

This is the deliberate choice recorded in the Phase 1 plan (AD-2): `universal_sql`, `dhis2`,
`documents`, `rest_api` and `reporting` are working, tested and verified end-to-end. Rewriting them
into capabilities would break a proven system to satisfy an abstraction. Wrapping them costs one
file and leaves `app/tools/connectors/*` byte-for-byte unchanged, along with `data_agent.py`,
`research_agent.py`, `router.py` and `governance_gate.py` — the graph keeps calling connectors
exactly as before, while the capability API calls the same objects through this adapter.

The two abstractions coexist on purpose during Phase 1. Collapsing `Connector` into `Capability` is
a later phase's job, once the capability surface has earned that trust.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field

from app.tools.connectors.base import Connector, ConnectorContext, ConnectorQueryResult
from app.tools.connectors.phi_redacting import PhiRedactingConnector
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

logger = logging.getLogger("hiva.fabric.connector_capability")


class QueryInput(BaseModel):
    """Mirrors the existing `QueryDataTool`'s input (app/tools/registry.py) so the capability API and
    the graph's tool call are asking the connector for exactly the same thing."""

    question: str = Field(min_length=1, description="A natural-language question about the connected source.")


class QueryOutput(BaseModel):
    """A projection of `ConnectorQueryResult`, minus its transport-level fields.

    `success`/`error` are dropped because they are carried by `CapabilityResult` itself — duplicating
    them inside the payload would let the two disagree, and callers would have to guess which one is
    authoritative. `execution_ms` moves up to the result for the same reason.
    """

    answer: str | None = None
    data: list[dict[str, Any]] | None = None
    row_count: int = 0
    query_used: str | None = None
    explanation: str | None = None
    confidence: float = 0.0
    source: str = ""


class ConnectorCapability:
    """Wraps one `Connector`'s read path. Constructed per registration, so the same connector class
    can be exposed under several capability names if a host ever needs that."""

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
        tenant_resolver: Callable[[str], Awaitable[str | None]] | None = None,
        connection_type_resolver: Callable[[str], Awaitable[str | None]] | None = None,
        domain: CapabilityDomain | None = None,
        supported_healthcare_domains: list[str] | None = None,
        documentation: str | None = None,
    ) -> None:
        self._connector = connector
        # Both injected so this adapter can be exercised without a database. The default is the
        # real lookup; a test supplies its own. Without this the class reaches for Postgres inside
        # execute(), which makes a unit test of the mapping logic an integration test by accident.
        self._resolve_tenant = tenant_resolver
        self._resolve_connection_type = connection_type_resolver
        self.descriptor = CapabilityDescriptor(
            name=name,
            version=version,
            title=title,
            description=description,
            category=category,
            stability=stability,
            permissions=CapabilityPermissions(
                required_roles=required_roles or [],
                mutating=False,  # this adapter exposes `query` only; mutations go through the
                # governance gate via the connector's plan_mutation/execute_mutation pair
                requires_approval=False,
                # ADR-011: derived from whether `connector` is actually a `PhiRedactingConnector`,
                # not hand-listed per capability name — the two can never drift, because this IS
                # the same wrapping decision `build_default_connector_registry()` made, read back
                # rather than duplicated.
                requires_phi_access=isinstance(connector, PhiRedactingConnector),
            ),
            tags=tags or [connector.connector_type],
            owner="hiva-orchestrator",
            domain=domain,
            supported_healthcare_domains=supported_healthcare_domains or [],
            documentation=documentation,
            # Every ConnectorCapability wraps exactly one connector, so this is always a
            # single-element list — never invented or widened by hand, so it can't drift from
            # what the wrapped connector actually is.
            supported_connector_types=[connector.connector_type],
            input_model=QueryInput,
            output_model=QueryOutput,
        )

    @property
    def connector_type(self) -> str:
        return self._connector.connector_type

    async def _connector_context(self, ctx: CapabilityContext) -> ConnectorContext:
        """The one place `CapabilityContext` becomes `ConnectorContext`.

        The tenant id is *translated*, not copied: `CapabilityContext.tenant_id` is the external
        `org_id` JWT claim, while every connector expects this service's internal tenant UUID (see
        `resolve_internal_tenant_id` for the full explanation, and `conversations.py`, which puts
        the internal form into graph state for the same connectors).
        """
        if self._resolve_tenant is None:
            from app.fabric.adapters import resolve_internal_tenant_id

            self._resolve_tenant = resolve_internal_tenant_id

        internal_tenant_id = await self._resolve_tenant(ctx.tenant_id)
        if internal_tenant_id is None:
            # A safety net rather than the common path: when invoked through the capability API the
            # audit sink's get-or-create has already created the bridge row moments earlier, so the
            # tenant is essentially always found. This branch covers a capability invoked outside
            # that path (a worker, a future host) where no such row exists yet. Reported as a
            # configuration gap — no retry fixes an unknown tenant — rather than as a connector
            # failure the caller might retry forever.
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service, so it has no "
                f"connections to invoke {self.descriptor.name} against.",
                tenant_id=ctx.tenant_id,
            )

        if ctx.connection_id:
            await self._validate_connection_type(ctx.connection_id)

        return ConnectorContext(
            tenant_id=internal_tenant_id,
            connection_id=ctx.connection_id,
            user_bearer_token=ctx.bearer_token,
        )

    async def _validate_connection_type(self, connection_id: str) -> None:
        """Confirms the connection the caller named is actually the kind this capability wraps,
        before spending a real upstream call finding that out the hard way.

        Absence — an unknown `connection_id` — is deliberately NOT rejected here: that is a
        connector-level concern (a nonexistent connection means falling back to the tenant's
        default, or the connector's own credential-resolution failure), and duplicating that
        judgment call in two places is how they'd eventually disagree. Only a *known* connection
        of the *wrong* type is rejected — that mismatch is unambiguous and belongs here, in the
        one place `supported_connector_types` is declared and enforced.
        """
        if self._resolve_connection_type is None:
            from app.fabric.adapters import resolve_connection_type

            self._resolve_connection_type = resolve_connection_type

        actual_type = await self._resolve_connection_type(connection_id)
        if actual_type is None or actual_type == self.connector_type:
            return

        raise InvalidCapabilityInput(
            f"Connection {connection_id!r} is a {actual_type!r} connection, but "
            f"{self.descriptor.name!r} only supports {self.descriptor.supported_connector_types!r}.",
            connection_id=connection_id,
            actual_connector_type=actual_type,
            supported_connector_types=self.descriptor.supported_connector_types,
        )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = QueryInput.model_validate(request.payload)
        started = time.monotonic()

        # Resolved outside the try: this raises a typed PermissionDenied for an unconfigured tenant,
        # and the broad `except` below would otherwise rewrap it as "the connector could not be
        # reached" — turning an actionable 403 into a misleading 503 the caller would retry forever.
        connector_ctx = await self._connector_context(ctx)

        try:
            result: ConnectorQueryResult = await self._connector.query(parsed.question, connector_ctx)
        except Exception as exc:
            # Connectors reach out to databases, admin_chat and third-party APIs; a transport
            # failure is "this capability can't serve right now", not a bug in the request. Typed as
            # CapabilityUnavailable (503) so a caller can distinguish it from a 500 and retry.
            logger.exception("Connector %s failed for tenant %s", self.connector_type, ctx.tenant_id)
            raise CapabilityUnavailable(
                f"The {self.connector_type} connector could not be reached: {exc}",
                connector_type=self.connector_type,
            ) from exc

        elapsed_ms = result.execution_ms if result.execution_ms is not None else int((time.monotonic() - started) * 1000)

        if not result.success:
            # A connector reporting failure is a legitimate outcome, not an exception: the question
            # may simply be unanswerable against this source. Reported as an unsuccessful result so
            # the caller sees the connector's own explanation rather than a generic error.
            return CapabilityResult(
                success=False,
                capability=self.descriptor.name,
                version=self.descriptor.version,
                error=CapabilityUnavailable(result.error or "The connector reported failure.").to_info(),
                execution_ms=elapsed_ms,
                correlation_id=ctx.correlation_id,
            )

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=QueryOutput(
                answer=result.answer,
                data=result.data,
                row_count=result.row_count,
                query_used=result.query_used,
                explanation=result.explanation,
                confidence=result.confidence,
                source=result.source or self.connector_type,
            ).model_dump(),
            execution_ms=elapsed_ms,
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        """Reports what is knowable without a tenant, and says so rather than overclaiming.

        `Connector.test_connection` requires a `ConnectorContext` — i.e. a tenant whose credentials
        and connection row can be resolved — but `health()` is contractually tenant-free (a
        diagnostics endpoint must not have to impersonate someone). So this confirms the connector is
        registered and structurally sound; per-tenant reachability is genuinely verified on each
        invocation, and reporting HEALTHY here would be asserting something unverified.
        """
        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail=(
                f"Connector {self.connector_type!r} is registered. Per-tenant connectivity is not "
                "checked here (it requires tenant credentials) and is verified on each invocation."
            ),
            upstream={self.connector_type: "registered"},
        )
