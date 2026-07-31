"""
The one path through which a capability is invoked.

Everything a capability invocation must always do — authorize, validate, bind tenant context, write
audit, emit events — happens here, exactly once, for every capability. That is the whole point of a
uniform surface: a capability author cannot forget to check permissions or skip their own audit
trail, because they were never given the opportunity to do either.

Ordering is deliberate and worth stating, because it encodes what happens when things go wrong:

1. Resolve, authorize, validate — all before anything is recorded. A request that was never going
   to run should not leave an "invoked" row implying it did.
2. Audit `invoked`, then publish `capability.invoked`. Audit first, always: it is the durable record
   and it is allowed to fail the request; events are for reacting and never fail anything.
3. Execute.
4. Audit the outcome, then publish the matching event.

So an action always has a preceding audit row, and an emitted event always has a corresponding
audit row behind it — but never the reverse, since a dropped event must not invalidate a real record.
"""

import asyncio
import logging
import time
from typing import Any

from shared.auth.models import RoleHierarchy
from shared.fabric.context import bind_context
from shared.fabric.contracts import (
    ApprovalRequired,
    Capability,
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityError,
    CapabilityExecutionFailed,
    CapabilityHealth,
    CapabilityRequest,
    CapabilityResult,
    CapabilityTimeout,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.ports import AuditRecord, AuditSink, EventPublisher, EventType, PlatformEvent
from shared.fabric.registry import CapabilityRegistry

logger = logging.getLogger("hiva.fabric.host")

ORG_ROLE_HIERARCHY: dict[str, set[str]] = {"org_admin": {"org_viewer"}}
"""Inheritance for the `org_*` role vocabulary.

`shared.auth.RoleHierarchy` covers the platform's `claims:*`/`clinical:*`/`admin:*` roles, but the
tokens this service actually receives carry `org_role` — `org_admin` or `org_viewer` (see
app/core/auth.py) — which that hierarchy says nothing about. Without this, an org_admin would be
refused a capability requiring org_viewer, which is plainly wrong.

Declared here rather than added to shared/auth/models.py on purpose: chatbot_platform and admin_chat
also consume that hierarchy, and silently widening a shared authorization table to fix an
orchestrator-local gap is how one service's convenience becomes another's privilege escalation.
Consolidating the two vocabularies is real work and belongs in its own change.
"""


def effective_roles(roles: list[str]) -> set[str]:
    """Expands assigned roles through both hierarchies. A higher role satisfies a lower requirement."""
    expanded = set(RoleHierarchy.get_effective_roles(roles))
    for role in list(expanded):
        expanded |= ORG_ROLE_HIERARCHY.get(role, set())
    return expanded


def is_authorized(descriptor: CapabilityDescriptor, roles: list[str]) -> bool:
    """Empty `required_roles` means any authenticated member of the tenant. It does NOT mean
    unauthenticated — a caller only ever reaches this having presented a verified token."""
    required = descriptor.permissions.required_roles
    if not required:
        return True
    return bool(effective_roles(roles) & set(required))


class CapabilityHost:
    """Invokes capabilities from the registry, uniformly.

    Constructed per request, because `audit_sink` is bound to the request's database session. The
    registry and publisher are process-wide and injected in.
    """

    def __init__(
        self,
        registry: CapabilityRegistry,
        audit_sink: AuditSink | None,
        events: EventPublisher,
    ) -> None:
        self._registry = registry
        self._audit = audit_sink
        self._events = events

    def _require_audit(self) -> AuditSink:
        """`audit_sink` is optional only so read-only surfaces (the diagnostics sweep) can be built
        without a database session — otherwise diagnostics would fail precisely when the database is
        the thing that is broken. Invocation is a different matter: running a capability with no
        way to record that it ran is never acceptable, so this fails loudly rather than degrading."""
        if self._audit is None:
            raise RuntimeError(
                "This CapabilityHost was constructed without an audit sink and cannot invoke "
                "capabilities. Build it with PostgresAuditSink(session) for invocation."
            )
        return self._audit

    def catalogue(self, ctx: CapabilityContext, *, include_deprecated: bool = False) -> list[CapabilityDescriptor]:
        """What this caller may actually invoke.

        Filtered by role rather than listing everything: a catalogue advertising capabilities that
        return 403 is a worse experience than a shorter, honest one, and it leaks which capabilities
        a tenant's other roles have.
        """
        return [
            descriptor
            for descriptor in self._registry.descriptors(include_deprecated=include_deprecated)
            if is_authorized(descriptor, ctx.roles)
        ]

    def describe(self, name: str, version: str | None, ctx: CapabilityContext) -> CapabilityDescriptor:
        descriptor = self._registry.describe(name, version)
        if not is_authorized(descriptor, ctx.roles):
            # Same error as an unknown capability would give, deliberately: distinguishing "exists
            # but you may not see it" from "does not exist" tells an unauthorized caller what is
            # installed.
            raise PermissionDenied(
                f"This token's roles do not permit {descriptor.qualified_name}.",
                required_roles=descriptor.permissions.required_roles,
            )
        return descriptor

    async def invoke(
        self,
        name: str,
        request: CapabilityRequest,
        ctx: CapabilityContext,
        *,
        version: str | None = None,
    ) -> CapabilityResult:
        capability: Capability = self._registry.resolve(name, version)
        descriptor = capability.descriptor

        if not is_authorized(descriptor, ctx.roles):
            raise PermissionDenied(
                f"This token's roles do not permit {descriptor.qualified_name}.",
                required_roles=descriptor.permissions.required_roles,
            )

        if descriptor.permissions.requires_approval:
            # Fails closed rather than executing. This surface deliberately does NOT implement its
            # own approval mechanism: the orchestrator already has a real one — a checkpointed
            # LangGraph interrupt() driven through the conversation endpoints — and a second,
            # subtly different gate here is exactly the kind of divergence that ends with a gated
            # action running ungated. See docs/platform/adr/ADR-005.
            raise ApprovalRequired(
                f"{descriptor.qualified_name} requires human approval and cannot be invoked "
                "directly. Send it as a conversation turn with \"action\": true, then approve via "
                "POST /api/v2/conversations/{conversation_id}/messages/{turn_id}/approval.",
                capability=descriptor.name,
            )

        validated = self._validate(descriptor, request)

        started = time.monotonic()
        with bind_context(ctx):
            await self._record_invoked(descriptor, ctx, validated)

            try:
                # `timeout=None` makes `wait_for` behave as a plain `await` — no conditional
                # needed for the common case of a capability declaring no timeout at all.
                result = await asyncio.wait_for(
                    capability.execute(validated, ctx), timeout=descriptor.permissions.timeout_seconds
                )
            except TimeoutError as exc:
                # Python 3.11+: asyncio.TimeoutError IS the builtin TimeoutError, so this one
                # clause also catches asyncio's own timeout — but that unification cuts both ways.
                # `wait_for` only converts ITS OWN deadline into TimeoutError; if the capability's
                # own code raises a bare TimeoutError before that deadline (its own upstream call
                # timing out, say), it propagates through `wait_for` completely undisturbed and
                # lands here too — confirmed empirically, not assumed, because the two are provably
                # indistinguishable from inside this except clause. So when `timeout_seconds` is
                # None, this cannot be OUR deadline (there wasn't one) and the message below must
                # not claim otherwise — "exceeded its Nones timeout" was the actual first draft of
                # this message before that case was checked.
                timeout_seconds = descriptor.permissions.timeout_seconds
                if timeout_seconds is not None:
                    message = f"{descriptor.qualified_name} exceeded its {timeout_seconds}s timeout."
                else:
                    message = (
                        f"{descriptor.qualified_name} raised a timeout internally; no "
                        "fabric-level timeout_seconds is declared for it, so this was not this "
                        "host's own deadline."
                    )
                logger.warning("Capability %s timed out (declared timeout_seconds=%s)", descriptor.qualified_name, timeout_seconds)
                wrapped_timeout = CapabilityTimeout(
                    message, capability=descriptor.name, timeout_seconds=timeout_seconds
                )
                await self._record_outcome(
                    descriptor, ctx, success=False, error=wrapped_timeout.to_info().model_dump()
                )
                raise wrapped_timeout from exc
            except CapabilityError as exc:
                await self._record_outcome(descriptor, ctx, success=False, error=exc.to_info().model_dump())
                raise
            except Exception as exc:
                # A capability raising something untyped is a bug in that capability, not a
                # transport-layer failure — it is caught here so one misbehaving capability cannot
                # take down the request handler or escape unaudited.
                logger.exception("Capability %s raised an unhandled exception", descriptor.qualified_name)
                wrapped = CapabilityExecutionFailed(
                    f"{descriptor.name} failed unexpectedly: {exc}", capability=descriptor.name
                )
                await self._record_outcome(descriptor, ctx, success=False, error=wrapped.to_info().model_dump())
                raise wrapped from exc

            if result.execution_ms is None:
                result = result.model_copy(update={"execution_ms": int((time.monotonic() - started) * 1000)})
            if result.correlation_id is None:
                result = result.model_copy(update={"correlation_id": ctx.correlation_id})

            await self._record_outcome(
                descriptor,
                ctx,
                success=result.success,
                error=result.error.model_dump() if result.error else None,
                execution_ms=result.execution_ms,
            )

        return result

    def _validate(self, descriptor: CapabilityDescriptor, request: CapabilityRequest) -> CapabilityRequest:
        """Validates the payload against the descriptor's declared input model, then hands the
        *coerced* payload onward — so defaults declared in the model are applied once, here, rather
        than each capability re-deriving them."""
        try:
            parsed = descriptor.input_model.model_validate(request.payload)
        except Exception as exc:
            raise InvalidCapabilityInput(
                f"Payload does not match {descriptor.qualified_name}'s input contract: {exc}",
                capability=descriptor.name,
            ) from exc
        return request.model_copy(update={"payload": parsed.model_dump()})

    async def _record_invoked(
        self, descriptor: CapabilityDescriptor, ctx: CapabilityContext, request: CapabilityRequest
    ) -> None:
        await self._require_audit().record(
            AuditRecord(
                tenant_id=ctx.tenant_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.user_id or "unknown",
                action="capability.invoked",
                resource_type="capability",
                resource_id=descriptor.qualified_name,
                details={
                    "payload": _redact(request.payload),
                    "mutating": descriptor.permissions.mutating,
                },
                correlation_id=ctx.correlation_id,
            )
        )
        await self._publish(EventType.CAPABILITY_INVOKED, descriptor, ctx, {})

    async def _record_outcome(
        self,
        descriptor: CapabilityDescriptor,
        ctx: CapabilityContext,
        *,
        success: bool,
        error: dict[str, Any] | None = None,
        execution_ms: int | None = None,
    ) -> None:
        await self._require_audit().record(
            AuditRecord(
                tenant_id=ctx.tenant_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.user_id or "unknown",
                action="capability.succeeded" if success else "capability.failed",
                resource_type="capability",
                resource_id=descriptor.qualified_name,
                details={"error": error, "execution_ms": execution_ms},
                correlation_id=ctx.correlation_id,
            )
        )
        await self._publish(
            EventType.CAPABILITY_COMPLETED if success else EventType.CAPABILITY_FAILED,
            descriptor,
            ctx,
            {"error": error, "execution_ms": execution_ms},
        )

    async def _publish(
        self,
        event_type: EventType,
        descriptor: CapabilityDescriptor,
        ctx: CapabilityContext,
        payload: dict[str, Any],
    ) -> None:
        await self._events.publish(
            PlatformEvent(
                type=event_type,
                tenant_id=ctx.tenant_id,
                correlation_id=ctx.correlation_id,
                capability=descriptor.name,
                capability_version=descriptor.version,
                actor_id=ctx.user_id,
                payload=payload,
            )
        )

    async def health(self, name: str, version: str | None = None) -> CapabilityHealth:
        """Unauthorized on purpose at this layer — health is operational, not tenant data. The route
        that exposes it still requires authentication."""
        capability = self._registry.resolve(name, version)
        try:
            return await capability.health()
        except Exception as exc:
            # A capability whose health check itself fails is unhealthy, not unknown — and must not
            # be able to break a diagnostics sweep across every capability.
            logger.warning("Health check for %s raised: %s", name, exc)
            return CapabilityHealth(status=HealthStatus.UNHEALTHY, detail=f"Health check raised: {exc}")

    async def diagnostics(self) -> dict[str, Any]:
        """Every capability's health in one call, with an aggregate. Degraded rather than unhealthy
        when only some are impaired, so an operator can tell "one upstream is down" from
        "everything is down"."""
        results: dict[str, Any] = {}
        for descriptor in self._registry.descriptors():
            health = await self.health(descriptor.name, descriptor.version)
            results[descriptor.qualified_name] = health.model_dump(mode="json")

        statuses = {entry["status"] for entry in results.values()}
        if not statuses or statuses == {HealthStatus.HEALTHY.value}:
            overall = HealthStatus.HEALTHY
        elif HealthStatus.HEALTHY.value in statuses:
            overall = HealthStatus.DEGRADED
        else:
            overall = HealthStatus.UNHEALTHY

        return {"status": overall.value, "capabilities": results}


_REDACTED = "***redacted***"
_SENSITIVE_KEYS = {"password", "secret", "token", "api_key", "apikey", "authorization", "credential"}


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    """Audit rows are read during investigations and are append-only by design — a secret written
    into one cannot be deleted afterwards. Redaction is shallow-recursive by key name, which is
    imperfect but errs toward dropping too much rather than persisting a credential forever."""
    redacted: dict[str, Any] = {}
    for key, value in payload.items():
        if any(marker in key.lower() for marker in _SENSITIVE_KEYS):
            redacted[key] = _REDACTED
        elif isinstance(value, dict):
            redacted[key] = _redact(value)
        else:
            redacted[key] = value
    return redacted
