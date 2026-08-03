"""
`compliance.*` — reporting and oversight over the platform's own real, already hash-chained
`audit_events` history (app/models/audit.py, app/governance/audit.py). Neither capability here
builds new tamper-evidence machinery: `AuditRepository.verify_chain()` already existed and already
genuinely recomputes/verifies the chain — it was simply never reachable outside a raw DB check
before now. `query_events` (added to `AuditRepository` alongside it) is the one genuinely new piece,
a plain filtered SELECT, no different in kind from any other repository read in this codebase.

Same "no upstream at all, pure-ish computation over this host's own DB" posture as
`app/fabric/executive.py` — registered alongside it, not under `register_cross_service_capabilities`
(neither has a third-party upstream to health-check).

Each capability opens its own short-lived session (`async_session()`), matching
`ConnectionSecretResolver`/`PostgresAuditSink`'s established pattern in `app/fabric/adapters.py` —
reached from inside a capability's `execute()`, below any request-scoped session.

Tenant id translation is not optional here: `CapabilityContext.tenant_id` carries the external
`org_id` JWT claim, while `audit_events.tenant_id` stores the internal tenant UUID (see
`resolve_internal_tenant_id`'s own docstring in `app/fabric/adapters.py` for the full explanation —
confirmed by directly reading `PostgresAuditSink.record()`, not assumed from prose). Skipping this
translation, or silently falling back to a default, would be a real cross-tenant data leak — one
tenant's compliance report showing another tenant's access history — so an unresolvable tenant
raises `PermissionDenied` rather than querying with a missing or wrong id.

`compliance.access_report` deliberately excludes each event's raw `details` JSONB from its output:
that payload can carry another capability's raw arguments (e.g. clinical note text, a claim's full
assessment). A compliance report shows access *patterns* — who did what, to which resource, when —
not a replay of every payload a tenant's own operations may have logged. Stated here, not silently
dropped.

`required_roles=["org_admin"]` only on both capabilities — narrower than this codebase's usual
`[org_admin, org_viewer]` read convention. A deliberate, real security-conscious choice: this
surfaces who-accessed-what across the whole tenant, a materially more sensitive surface than any
other read capability registered here.
"""

import time
import uuid
from datetime import datetime, timezone
from typing import ClassVar

from pydantic import BaseModel, Field, field_validator

from app.core.database import async_session
from app.fabric.adapters import resolve_internal_tenant_id
from app.governance.audit import AuditRepository
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    PermissionDenied,
    Stability,
)

_REQUIRED_ROLES = ["org_admin"]


async def _resolve_internal_tenant_uuid(ctx: CapabilityContext, *, capability_name: str) -> uuid.UUID:
    internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
    if internal_tenant_id is None:
        raise PermissionDenied(
            f"Tenant {ctx.tenant_id!r} is not registered with this service, so it has no audit "
            f"history to invoke {capability_name} against.",
            tenant_id=ctx.tenant_id,
        )
    return uuid.UUID(internal_tenant_id)


class AccessReportInput(BaseModel):
    since: datetime | None = None
    until: datetime | None = None
    actor_id: str | None = None
    resource_type: str | None = None
    action: str | None = None
    limit: int = Field(default=100, ge=1, le=500)

    @field_validator("limit", mode="before")
    @classmethod
    def _default_when_explicitly_null(cls, value: int | None) -> int | None:
        """A real bug caught live: a caller (an LLM-authored workflow invocation, in particular)
        can supply `{"limit": null}` — a KEY that is present with an explicit `None` value, not an
        absent key. The Composition Engine's own `$var.` substitution only backs off to a
        capability's Pydantic default when a variable is entirely unsupplied
        (shared/fabric/composition/engine.py's `_MISSING` sentinel, whose own docstring states this
        distinction is deliberate) — an explicit `null` passes straight through. Without this,
        that legitimate "I have no specific limit" case crashes the step instead of falling back to
        this field's own default, exactly what a bare `int` type promises never to need."""
        return 100 if value is None else value


class AccessReportEvent(BaseModel):
    """Deliberately excludes `details` — see this module's docstring."""

    event_id: str
    actor_type: str
    actor_id: str
    action: str
    resource_type: str | None = None
    resource_id: str | None = None
    created_at: datetime


class AccessReportOutput(BaseModel):
    events: list[AccessReportEvent] = Field(default_factory=list)
    count: int = 0


class AccessReportCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="compliance.access_report",
        version="0.1.0",
        title="Report on tenant access history",
        description=(
            "Filtered report of this tenant's own audit trail — who did what, to which "
            "resource, when. Excludes each event's raw payload details; shows access patterns, "
            "not a replay of every argument logged."
        ),
        category="compliance",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=_REQUIRED_ROLES,
            mutating=False,
            requires_approval=False,
        ),
        tags=["compliance", "audit", "governance"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.COMPLIANCE_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit"],
        documentation="docs/platform/PHASE2.md (Compliance Intelligence)",
        input_model=AccessReportInput,
        output_model=AccessReportOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = AccessReportInput.model_validate(request.payload)
        started = time.monotonic()

        internal_tenant_id = await _resolve_internal_tenant_uuid(ctx, capability_name=self.descriptor.name)

        async with async_session() as session:
            events = await AuditRepository(session).query_events(
                internal_tenant_id,
                since=parsed.since,
                until=parsed.until,
                actor_id=parsed.actor_id,
                resource_type=parsed.resource_type,
                action=parsed.action,
                limit=parsed.limit,
            )

        output = AccessReportOutput(
            events=[
                AccessReportEvent(
                    event_id=str(e.event_id),
                    actor_type=e.actor_type,
                    actor_id=e.actor_id,
                    action=e.action,
                    resource_type=e.resource_type,
                    resource_id=e.resource_id,
                    created_at=e.created_at,
                )
                for e in events
            ],
            count=len(events),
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
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Reads this host's own database; no upstream.")


class VerifyAuditIntegrityInput(BaseModel):
    pass


class VerifyAuditIntegrityOutput(BaseModel):
    is_valid: bool
    first_broken_event_id: str | None = None
    checked_at: datetime


class VerifyAuditIntegrityCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="compliance.verify_audit_integrity",
        version="0.1.0",
        title="Verify audit chain integrity",
        description=(
            "Recomputes this tenant's real audit hash chain and confirms it has not been "
            "tampered with, using the same verify_chain() primitive app/governance/audit.py "
            "already implements — exposed as a capability for the first time."
        ),
        category="compliance",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=_REQUIRED_ROLES,
            mutating=False,
            requires_approval=False,
        ),
        tags=["compliance", "audit", "governance", "tamper-evidence"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.COMPLIANCE_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit"],
        documentation="docs/platform/PHASE2.md (Compliance Intelligence)",
        input_model=VerifyAuditIntegrityInput,
        output_model=VerifyAuditIntegrityOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        started = time.monotonic()
        internal_tenant_id = await _resolve_internal_tenant_uuid(ctx, capability_name=self.descriptor.name)

        async with async_session() as session:
            is_valid, first_broken_event_id = await AuditRepository(session).verify_chain(internal_tenant_id)

        output = VerifyAuditIntegrityOutput(
            is_valid=is_valid,
            first_broken_event_id=first_broken_event_id,
            checked_at=datetime.now(timezone.utc),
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
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Reads this host's own database; no upstream.")


def build_capabilities() -> list[AccessReportCapability | VerifyAuditIntegrityCapability]:
    return [AccessReportCapability(), VerifyAuditIntegrityCapability()]
