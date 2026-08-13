"""
`data.suggest_phi_classification` / `data.confirm_phi_classification` (ADR-011) — the
machine-suggested, human-confirmed half of PHI de-identification. Neither capability transforms
any data; they only establish the per-tenant `phi_column_classifications` policy that
`PhiRedactingConnector` (app/tools/connectors/phi_redacting.py) reads at query time.

Same "no upstream at all, reads/writes this host's own DB" posture as `app/fabric/compliance.py` —
registered alongside it, not under `register_cross_service_capabilities`. Unlike `compliance.py`,
this module DOES reach an upstream indirectly: `suggest`'s schema introspection goes through a real
connector's `fetch_schema()`, which is why it takes an injected `ConnectorRegistry` rather than
opening no external connection at all.

**Suggestion scope, stated explicitly rather than silently narrowed:** `suggest` classifies by
column NAME only (against `phi_taxonomy.py`'s denylists, via the shared `suggest_column_policy()`),
never by sampling real row values. The `Connector` Protocol's `query()` takes a natural-language
question, not a literal SQL/sample primitive — running an LLM-mediated query against a tenant's
live data just to sniff PHI shapes would be a strange thing for a *privacy* feature to do, and
there is no safe literal-sample path in today's connector abstraction to use instead.

**This has a real, stated consequence for enforcement, not just suggestion:**
`PhiRedactingConnector` (app/tools/connectors/phi_redacting.py) uses this exact same
`suggest_column_policy()` heuristic as its fallback for any column with no *confirmed*
classification — deliberately the same function, so suggestion and enforcement can never silently
drift on what an unclassified `dob`-looking column defaults to. But this means a column named `x1`
holding NINs is unprotected in BOTH places: it was never suggested, and the enforcement fallback
matches on the identical heuristic that missed it. The real safety guarantee this system provides
is narrower and honest about it: every column an administrator has explicitly confirmed IS always
enforced, and every column whose *name* looks like a known identifier shape is protected even
unconfirmed — a column that is neither is a genuine, disclosed gap (see ADR-011), not a silently
accepted one. Closing it requires either mandatory review of every real column before a connection
is usable, or real value-level PHI detection — both explicitly out of scope for this increment.
"""

import time
import uuid
from datetime import datetime, timezone
from typing import ClassVar

from pydantic import BaseModel, Field

from app.core.database import async_session
from app.core.phi_taxonomy import PhiClassification, TransformStrategy, suggest_column_policy
from app.fabric.adapters import resolve_internal_tenant_id
from app.models.phi_classification import PhiColumnClassification
from app.repositories.connection_repo import ConnectionRepository
from app.tools.connectors.base import ConnectorContext
from app.tools.registry import ConnectorRegistry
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

_READ_ROLES = ["org_admin", "org_viewer"]
_WRITE_ROLES = ["org_admin"]


async def _resolve_tenant_and_connection(
    ctx: CapabilityContext, connection_id: str, *, capability_name: str
) -> tuple[uuid.UUID, "object"]:
    """Shared by both capabilities: resolves the internal tenant UUID and loads the connection row,
    explicitly verifying the connection belongs to the calling tenant. Stricter than
    `ConnectorCapability`/`SchemaCapability`'s own connection-type-only check — deliberate here,
    since a wrong-tenant connection_id landing in a *written* `phi_column_classifications.tenant_id`
    would be a real data-integrity bug, not just a runtime query failure caught deeper in the
    stack."""
    internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
    if internal_tenant_id is None:
        raise PermissionDenied(
            f"Tenant {ctx.tenant_id!r} is not registered with this service, so it has no "
            f"connections to invoke {capability_name} against.",
            tenant_id=ctx.tenant_id,
        )
    tenant_uuid = uuid.UUID(internal_tenant_id)

    try:
        connection_uuid = uuid.UUID(connection_id)
    except ValueError:
        raise InvalidCapabilityInput(f"{connection_id!r} is not a valid connection id.")

    async with async_session() as session:
        connection = await ConnectionRepository(session).get(connection_uuid)

    if connection is None:
        raise InvalidCapabilityInput(f"Connection {connection_id!r} does not exist.")
    if connection.tenant_id != tenant_uuid:
        # Deliberately worded identically to an "unknown connection" — confirming or denying that
        # a connection_id belongs to *another* tenant is itself information a caller should not get.
        raise InvalidCapabilityInput(f"Connection {connection_id!r} does not exist.")

    return tenant_uuid, connection


# ── data.suggest_phi_classification ─────────────────────────────────────────


class SuggestPhiClassificationInput(BaseModel):
    connection_id: str = Field(min_length=1)


class ColumnSuggestion(BaseModel):
    entity_name: str
    column_name: str
    classification: str
    transform_strategy: str
    suggested_by: str = "machine"
    confirmed: bool = False


class SuggestPhiClassificationOutput(BaseModel):
    suggestions: list[ColumnSuggestion] = Field(default_factory=list)
    entity_count: int = 0


class SuggestPhiClassificationCapability:
    def __init__(self, connectors: ConnectorRegistry) -> None:
        self._connectors = connectors

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.suggest_phi_classification",
        version="0.1.0",
        title="Suggest PHI column classifications",
        description=(
            "Machine-suggested (never auto-applied) PHI classification for every column in a "
            "connection's live schema, by column name against a Nigerian-hospital-context "
            "denylist. Nothing is written or transformed by this capability — see "
            "data.confirm_phi_classification."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=_READ_ROLES,
            mutating=False,
            requires_approval=False,
            requires_phi_access=True,
        ),
        tags=["phi", "de-identification", "privacy"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit", "analytics"],
        documentation="docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
        input_model=SuggestPhiClassificationInput,
        output_model=SuggestPhiClassificationOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = SuggestPhiClassificationInput.model_validate(request.payload)
        started = time.monotonic()

        _, connection = await _resolve_tenant_and_connection(
            ctx, parsed.connection_id, capability_name=self.descriptor.name
        )

        try:
            connector = self._connectors.get(connection.connector_type)
        except KeyError as exc:
            raise CapabilityUnavailable(
                f"No {connection.connector_type!r} connector is registered on this host."
            ) from exc

        connector_ctx = ConnectorContext(tenant_id=str(connection.tenant_id), connection_id=str(connection.connection_id))
        try:
            schema = await connector.fetch_schema(connector_ctx)
        except Exception as exc:
            raise CapabilityUnavailable(
                f"The {connection.connector_type} connector could not be reached: {exc}",
            ) from exc

        suggestions: list[ColumnSuggestion] = []
        for entity in schema.entities:
            for field in entity.fields:
                field_name = field.get("name", "")
                if not field_name:
                    continue
                classification, transform_strategy = suggest_column_policy(field_name)
                suggestions.append(
                    ColumnSuggestion(
                        entity_name=entity.name,
                        column_name=field_name,
                        classification=classification.value,
                        transform_strategy=transform_strategy.value,
                    )
                )

        output = SuggestPhiClassificationOutput(suggestions=suggestions, entity_count=len(schema.entities))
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
            detail="Reads a connector's fetch_schema(); per-tenant reachability verified per invocation.",
        )


# ── data.confirm_phi_classification ─────────────────────────────────────────


class ClassificationConfirmation(BaseModel):
    entity_name: str = Field(min_length=1)
    column_name: str = Field(min_length=1)
    classification: str
    transform_strategy: str


class ConfirmPhiClassificationInput(BaseModel):
    connection_id: str = Field(min_length=1)
    classifications: list[ClassificationConfirmation] = Field(min_length=1)


class ConfirmPhiClassificationOutput(BaseModel):
    confirmed_count: int = 0


class ConfirmPhiClassificationCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.confirm_phi_classification",
        version="0.1.0",
        title="Confirm PHI column classifications",
        description=(
            "Records a tenant admin's confirmed PHI classification for one or more columns of a "
            "connection. Append-only: superseding a prior classification writes a new row rather "
            "than overwriting it. This is the only way phi_column_classifications is ever written."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=_WRITE_ROLES,
            mutating=True,
            requires_approval=False,
            requires_phi_access=True,
        ),
        tags=["phi", "de-identification", "privacy"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit", "analytics"],
        documentation="docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
        input_model=ConfirmPhiClassificationInput,
        output_model=ConfirmPhiClassificationOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ConfirmPhiClassificationInput.model_validate(request.payload)
        started = time.monotonic()

        valid_classifications = {c.value for c in PhiClassification}
        valid_strategies = {s.value for s in TransformStrategy}
        for c in parsed.classifications:
            if c.classification not in valid_classifications:
                raise InvalidCapabilityInput(f"Unknown classification {c.classification!r}.")
            if c.transform_strategy not in valid_strategies:
                raise InvalidCapabilityInput(f"Unknown transform_strategy {c.transform_strategy!r}.")

        tenant_uuid, connection = await _resolve_tenant_and_connection(
            ctx, parsed.connection_id, capability_name=self.descriptor.name
        )

        now = datetime.now(timezone.utc)
        confirmed_count = 0
        async with async_session() as session:
            for c in parsed.classifications:
                await session.execute(
                    PhiColumnClassification.__table__.update()
                    .where(
                        PhiColumnClassification.tenant_id == tenant_uuid,
                        PhiColumnClassification.connection_id == connection.connection_id,
                        PhiColumnClassification.entity_name == c.entity_name,
                        PhiColumnClassification.column_name == c.column_name,
                        PhiColumnClassification.superseded_at.is_(None),
                    )
                    .values(superseded_at=now)
                )
                session.add(
                    PhiColumnClassification(
                        tenant_id=tenant_uuid,
                        connection_id=connection.connection_id,
                        entity_name=c.entity_name,
                        column_name=c.column_name,
                        classification=c.classification,
                        transform_strategy=c.transform_strategy,
                        suggested_by="human",
                        confirmed=True,
                        confirmed_by=ctx.user_id,
                        confirmed_at=now,
                    )
                )
                confirmed_count += 1
            await session.commit()

        output = ConfirmPhiClassificationOutput(confirmed_count=confirmed_count)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Writes this host's own database; no upstream.")


def build_capabilities(
    connectors: ConnectorRegistry,
) -> list[SuggestPhiClassificationCapability | ConfirmPhiClassificationCapability]:
    return [SuggestPhiClassificationCapability(connectors), ConfirmPhiClassificationCapability()]
