"""
The Unified API Gateway's capability surface — one uniform way to discover, describe, invoke and
health-check every capability, current or future.

Deliberately thin. All the behaviour lives in `app/fabric/host.py`; this module only translates
between HTTP and that host, which is what keeps the invocation semantics identical whether a
capability is reached from here, from the conversational graph, or from a future worker. The one
piece of real logic here is the error mapping, and it is a single generic handler driven by
`CapabilityError.status_code` rather than a per-route try/except — so a new error type gets a correct
HTTP status without touching any route.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import require_platform_admin
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.core.graph_state import UserContext
from app.fabric.adapters import PostgresApprovalStore, PostgresAuditSink, PostgresLifecycleStore
from app.fabric.host import CapabilityHost
from app.fabric.registry import get_capability_registry
from shared.fabric.contracts import CapabilityContext, CapabilityError, CapabilityRequest
from shared.middleware.rate_limiting import RateLimitExceeded, RateLimiter

logger = logging.getLogger("hiva.api.capabilities")

router = APIRouter(prefix="/api/v2/capabilities", tags=["capabilities"])

# RC1 review (docs/platform/RC1-REVIEW.md §1, finding #2): one bucket per (tenant, capability
# name) — a runaway or malicious tenant is bounded per capability rather than able to exhaust one
# shared quota by spreading calls across capability names, and one noisy capability doesn't burn
# a tenant's whole budget for every other one. Process-wide singleton, matching how
# `get_capability_registry()` is itself a process-wide lazy singleton (registry.py) — a per-request
# instance would reset every bucket on every call, defeating the point.
_invoke_rate_limiter = RateLimiter(
    requests_per_minute=settings.CAPABILITY_INVOKE_RATE_LIMIT_PER_MINUTE,
    burst=settings.CAPABILITY_INVOKE_RATE_LIMIT_BURST,
)


def _enforce_invoke_rate_limit(user: UserContext, name: str) -> None:
    try:
        _invoke_rate_limiter.check(f"{user.tenant_id}:{name}")
    except RateLimitExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": "Too many invocations of this capability; slow down and retry shortly.",
                "details": {"key": exc.key},
            },
        )


def get_host(request: Request, db: AsyncSession = Depends(get_db)) -> CapabilityHost:
    """Per-request host: the audit sink is bound to this request's session so a capability's audit
    row commits (or rolls back) with the rest of the request's work.

    The event publisher is process-wide and is stashed on `app.state` at startup — read via
    `getattr` with a Null fallback so this router stays importable and testable without the full
    lifespan having run.
    """
    from shared.fabric.adapters import NullEventPublisher

    events = getattr(request.app.state, "event_publisher", None) or NullEventPublisher()
    return CapabilityHost(
        registry=get_capability_registry(),
        audit_sink=PostgresAuditSink(db),
        events=events,
        lifecycle=PostgresLifecycleStore(),
        approvals=PostgresApprovalStore(),
    )


def to_context(user: UserContext, request: Request, connection_id: str | None = None) -> CapabilityContext:
    """Builds the tenant-scoped context from the *verified* token — never from a header.

    Adopts the correlation id the ASGI middleware already bound for this request, so audit rows,
    logs, spans and events all carry the same id the caller saw in their response headers.
    """
    from shared.fabric.context import current_correlation_id

    correlation_id = current_correlation_id()
    ctx = CapabilityContext(
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        roles=user.roles,
        bearer_token=user.bearer_token,
        connection_id=connection_id,
        attributes={"path": request.url.path},
    )
    return ctx.with_correlation_id(correlation_id) if correlation_id else ctx


def _http_error(exc: CapabilityError) -> HTTPException:
    """One mapping for every typed failure, driven by the error's own declared status code."""
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message, "details": exc.details},
    )


class CapabilitySummary(BaseModel):
    """Catalogue entry — metadata without the full JSON Schemas, which would make a listing of
    every capability needlessly large."""

    name: str
    version: str
    title: str
    description: str
    category: str
    stability: str
    tags: list[str]
    owner: str | None
    mutating: bool
    requires_approval: bool
    required_roles: list[str]
    enabled: bool


class LifecycleActionRequest(BaseModel):
    reason: str | None = Field(default=None, description="Why — recorded for the admin audit trail.")


class LifecycleStateOut(BaseModel):
    capability_name: str
    capability_version: str
    enabled: bool
    updated_by: str | None
    reason: str | None
    resolves_to_version: str | None = Field(
        default=None,
        description="After this action, which version an unpinned invocation of this name now "
        "resolves to — confirmation an operator can act on without a second query.",
    )


class InvokeRequest(BaseModel):
    payload: dict = Field(default_factory=dict)
    options: dict = Field(default_factory=dict)
    idempotency_key: str | None = None
    connection_id: str | None = Field(
        default=None, description="Which registered connection to act against. Defaults to the tenant's."
    )
    version: str | None = Field(
        default=None,
        description="Pin an exact capability version. Omit to get the highest stable version.",
    )


@router.get("", response_model=list[CapabilitySummary])
async def list_capabilities(
    request: Request,
    include_deprecated: bool = Query(default=False),
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
) -> list[CapabilitySummary]:
    """Only what this caller may actually invoke — see CapabilityHost.catalogue for why it is
    filtered rather than listed in full."""
    ctx = to_context(user, request)
    return [
        CapabilitySummary(
            name=d.name,
            version=d.version,
            title=d.title,
            description=d.description,
            category=d.category,
            stability=d.stability.value,
            tags=d.tags,
            owner=d.owner,
            mutating=d.permissions.mutating,
            requires_approval=d.permissions.requires_approval,
            required_roles=d.permissions.required_roles,
            enabled=await host.is_enabled(d.name, d.version),
        )
        for d in host.catalogue(ctx, include_deprecated=include_deprecated)
    ]


@router.get("/{name}")
async def describe_capability(
    name: str,
    request: Request,
    version: str | None = Query(default=None),
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
) -> dict:
    """The full versioned contract, including input/output JSON Schema — this is what an SDK
    generates against and what a caller validates their payload with."""
    try:
        descriptor = host.describe(name, version, to_context(user, request))
        enabled = await host.is_enabled(descriptor.name, descriptor.version)
    except CapabilityError as exc:
        raise _http_error(exc)
    return {**descriptor.model_dump(mode="json"), "enabled": enabled}


@router.get("/{name}/health")
async def capability_health(
    name: str,
    version: str | None = Query(default=None),
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
) -> dict:
    try:
        health = await host.health(name, version)
    except CapabilityError as exc:
        raise _http_error(exc)
    return health.model_dump(mode="json")


@router.post("/{name}/invoke")
async def invoke_capability(
    name: str,
    body: InvokeRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
) -> dict:
    """The single uniform invocation path.

    Note what is NOT here: no per-capability branching, no capability-specific validation, no
    bespoke auth. Adding a capability adds nothing to this function.
    """
    _enforce_invoke_rate_limit(user, name)
    ctx = to_context(user, request, connection_id=body.connection_id)
    try:
        result = await host.invoke(
            name,
            CapabilityRequest(
                payload=body.payload, options=body.options, idempotency_key=body.idempotency_key
            ),
            ctx,
            version=body.version,
        )
    except CapabilityError as exc:
        raise _http_error(exc)
    return result.model_dump(mode="json")


class DecideApprovalRequest(BaseModel):
    approved: bool
    reason: str | None = Field(
        default=None, description="Why — recorded on the approval record, especially useful for a rejection."
    )


@router.post("/approvals/{approval_id}/decide")
async def decide_approval(
    approval_id: str,
    body: DecideApprovalRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
) -> dict:
    """A.6: the capability-API-native approval gate (ADR-005's own "Revisit when"). Distinct from
    `POST /api/v2/conversations/{conversation_id}/messages/{turn_id}/approval` — that route resumes
    a paused conversational turn; this one decides (and, if approved, immediately executes) a
    capability invoked directly through this API, which had no way to complete at all before this
    existed. Rejecting returns the decided record with `result: null`; approving returns both the
    decided record and the real execution result in one round trip.
    """
    ctx = to_context(user, request)
    try:
        record = await host.decide_approval(approval_id, ctx, approved=body.approved, reason=body.reason)
        result = await host.execute_approved(approval_id, ctx) if body.approved else None
    except CapabilityError as exc:
        raise _http_error(exc)
    return {
        "approval": record.model_dump(mode="json"),
        "result": result.model_dump(mode="json") if result is not None else None,
    }


def _to_lifecycle_out(state, resolves_to_version: str | None) -> LifecycleStateOut:
    return LifecycleStateOut(
        capability_name=state.capability_name,
        capability_version=state.capability_version,
        enabled=state.enabled,
        updated_by=state.updated_by,
        reason=state.reason,
        resolves_to_version=resolves_to_version,
    )


@router.post("/{name}/versions/{version}/enable")
async def enable_capability(
    name: str,
    version: str,
    body: LifecycleActionRequest,
    admin: UserContext = Depends(require_platform_admin),
    host: CapabilityHost = Depends(get_host),
) -> LifecycleStateOut:
    """Platform-wide — affects every tenant, not just the caller's own. Gated on `platform:admin`,
    not any `org_*` role; see `app/core/admin_auth.py` for why no new auth mechanism was needed
    to add this."""
    try:
        state = await host.set_enabled(name, version, True, actor_id=admin.user_id, reason=body.reason)
    except CapabilityError as exc:
        raise _http_error(exc)
    return _to_lifecycle_out(state, await host.resolves_to(name))


@router.post("/{name}/versions/{version}/disable")
async def disable_capability(
    name: str,
    version: str,
    body: LifecycleActionRequest,
    admin: UserContext = Depends(require_platform_admin),
    host: CapabilityHost = Depends(get_host),
) -> LifecycleStateOut:
    """The emergency kill switch this admin surface exists for. `resolves_to_version` in the
    response is what actually matters operationally: it is the real, post-disable answer to "what
    do unpinned callers get now" — computed the same way `invoke()` itself resolves an unpinned
    request, not a lifecycle-blind guess (see `CapabilityHost._resolve_unpinned`)."""
    try:
        state = await host.set_enabled(name, version, False, actor_id=admin.user_id, reason=body.reason)
    except CapabilityError as exc:
        raise _http_error(exc)
    return _to_lifecycle_out(state, await host.resolves_to(name))


@router.post("/{name}/versions/{version}/rollback")
async def rollback_capability(
    name: str,
    version: str,
    body: LifecycleActionRequest,
    admin: UserContext = Depends(require_platform_admin),
    host: CapabilityHost = Depends(get_host),
) -> LifecycleStateOut:
    """Sugar over disable, not a distinct mechanism: disabling the bad version is sufficient
    because `resolve_among`'s "prefer highest stable" policy already makes an unpinned caller fall
    back to the next-best enabled version automatically (see `CapabilityHost._resolve_unpinned`).
    Exposed as its own endpoint for the operational clarity of "I am rolling back a bad release",
    not because the underlying action differs from disable in any way."""
    try:
        state = await host.set_enabled(
            name, version, False, actor_id=admin.user_id,
            reason=body.reason or f"Rolled back from {version}",
        )
    except CapabilityError as exc:
        raise _http_error(exc)
    return _to_lifecycle_out(state, await host.resolves_to(name))
