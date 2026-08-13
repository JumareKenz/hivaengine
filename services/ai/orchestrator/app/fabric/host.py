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
import hashlib
import logging
import time
from typing import Any

from app.core.phi_transforms import redact_free_text
from shared.auth.models import RoleHierarchy
from shared.fabric.adapters import NullApprovalStore, NullLifecycleStore
from shared.fabric.context import bind_context
from shared.fabric.contracts import (
    ApprovalRequired,
    Capability,
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDisabled,
    CapabilityError,
    CapabilityExecutionFailed,
    CapabilityHealth,
    CapabilityNotFound,
    CapabilityRequest,
    CapabilityResult,
    CapabilityTimeout,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.ports import (
    ApprovalRecord,
    ApprovalStore,
    AuditRecord,
    AuditSink,
    EventPublisher,
    EventType,
    LifecycleState,
    LifecycleStore,
    PlatformEvent,
)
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
        lifecycle: LifecycleStore | None = None,
        approvals: ApprovalStore | None = None,
    ) -> None:
        self._registry = registry
        self._audit = audit_sink
        self._events = events
        # Defaults to "everything enabled" (NullLifecycleStore), not None + a branch scattered
        # through invoke() — matches events' NullEventPublisher precedent: a host that hasn't
        # wired up admin lifecycle management behaves exactly as it did before the feature existed.
        self._lifecycle = lifecycle or NullLifecycleStore()
        # Same precedent (A.6): a host that hasn't wired up Postgres-backed approval persistence
        # gets exactly pre-A.6 behavior — ApprovalRequired always raised, never an approval_id to
        # act on — via NullApprovalStore.create_pending() returning None (see invoke() below).
        self._approvals = approvals or NullApprovalStore()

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

    async def is_enabled(self, name: str, version: str | None = None) -> bool:
        """Thin pass-through for a route building a catalogue/describe response that wants to show
        admin-disabled state. Resolves the exact version the same way `invoke()` would (explicit
        pin, else highest-stable), so what a caller sees here always matches what `invoke()` would
        actually do — never a separate, potentially-stale answer."""
        descriptor = self._registry.describe(name, version)
        return await self._lifecycle.is_enabled(descriptor.name, descriptor.version)

    async def resolves_to(self, name: str) -> str | None:
        """Which version an unpinned invocation of `name` resolves to right now — the *real*
        answer, accounting for administrative disabling via the same `_resolve_unpinned` path
        `invoke()` uses, not a lifecycle-blind guess. Used by the admin lifecycle routes to report
        "here is what an unpinned caller gets now" immediately after a toggle, which is the entire
        point of exposing this: after disabling a broken v2, an operator needs to know whether
        callers actually fell back to v1 or whether nothing is left enabled at all.

        Deliberately unauthenticated: an admin administering a capability isn't necessarily
        authorized to invoke it under its own tenant-facing `required_roles`, and reporting this
        must not be blocked by that unrelated permission model. Returns None if nothing enabled
        remains (or the name isn't registered) rather than raising — a route reporting this is
        building a status summary, not performing an invocation that should fail.
        """
        try:
            _, descriptor = await self._resolve_unpinned(name)
        except CapabilityError:
            return None
        return descriptor.version

    async def _resolve_unpinned(self, name: str) -> tuple[Capability, CapabilityDescriptor]:
        """The unpinned-resolution path, shared by `invoke()` and `resolves_to()` so they can never
        disagree about which version an unpinned caller actually gets.

        Two-tier lookup, in order of cost: first ask whether the version `resolve(name)` would
        pick anyway is enabled (one cheap point check — the overwhelmingly common case, since most
        capabilities have nothing disabled). Only when that version turns out to be disabled does
        this fall back to the bulk `enabled_versions` query and `CapabilityRegistry.resolve_among`
        — one extra round trip, paid only in the rare case an operator has actually disabled
        something. Raises `CapabilityNotFound` (unregistered) or `CapabilityDisabled` (registered,
        but every version is currently disabled) — the caller decides how to present either.
        """
        default_descriptor = self._registry.resolve(name).descriptor  # CapabilityNotFound if unknown
        if await self._lifecycle.is_enabled(name, default_descriptor.version):
            return self._registry.resolve(name, default_descriptor.version), default_descriptor

        all_versions = self._registry.versions_of(name)
        enabled = await self._lifecycle.enabled_versions(name, all_versions)
        if not enabled:
            raise CapabilityDisabled(
                f"Every registered version of {name!r} is currently administratively disabled.",
                capability=name,
            )
        capability = self._registry.resolve_among(name, enabled)
        return capability, capability.descriptor

    async def lifecycle_state(self, name: str, version: str | None = None) -> LifecycleState:
        """The full admin record (who last changed it, why) — what the admin API's
        enable/disable/rollback routes return after acting, so an operator gets confirmation
        without a second query."""
        descriptor = self._registry.describe(name, version)
        return await self._lifecycle.describe(descriptor.name, descriptor.version)

    async def set_enabled(
        self, name: str, version: str | None, enabled: bool, *, actor_id: str, reason: str | None = None
    ) -> LifecycleState:
        """The admin mutation itself. Resolves `version` the same way every other lookup does, so
        "disable the current default" (no explicit version) does what an operator expects rather
        than requiring them to already know which version is live."""
        descriptor = self._registry.describe(name, version)
        await self._lifecycle.set_enabled(
            descriptor.name, descriptor.version, enabled, actor_id=actor_id, reason=reason
        )
        return await self._lifecycle.describe(descriptor.name, descriptor.version)

    async def invoke(
        self,
        name: str,
        request: CapabilityRequest,
        ctx: CapabilityContext,
        *,
        version: str | None = None,
    ) -> CapabilityResult:
        if version is not None:
            # Pinned: resolve exactly what was asked for, with no fallback — a caller who named an
            # exact version and gets a disabled one should be told that plainly, not silently
            # redirected to a different version they didn't ask for.
            capability: Capability = self._registry.resolve(name, version)
            descriptor = capability.descriptor
        else:
            # Unpinned: pick the best *enabled* version, not just the best version — see
            # _resolve_unpinned's docstring for why this can't be "resolve, then check" the way
            # the pinned branch is (which version's `required_roles` to authorize against is
            # itself part of what "resolve" has to decide here).
            capability, descriptor = await self._resolve_unpinned(name)

        if not is_authorized(descriptor, ctx.roles):
            raise PermissionDenied(
                f"This token's roles do not permit {descriptor.qualified_name}.",
                required_roles=descriptor.permissions.required_roles,
            )

        # Only reachable here for a PINNED request to a disabled version: the unpinned branch
        # above already guarantees an enabled result (_resolve_unpinned raises CapabilityDisabled
        # itself when nothing enabled remains), so re-checking here would be a redundant round
        # trip on every unpinned invocation — the overwhelmingly common case.
        #
        # Still before `_record_invoked` below, same as the authorization check above it — per
        # this module's opening docstring, "resolve, authorize, validate — all before anything is
        # recorded. A request that was never going to run should not leave an 'invoked' row
        # implying it did." Disabled joins PermissionDenied/ApprovalRequired/InvalidCapabilityInput
        # in that category; only a genuine execution attempt (the `capability.execute()` call
        # itself failing or timing out) produces an audit pair.
        if version is not None and not await self._lifecycle.is_enabled(descriptor.name, descriptor.version):
            state = await self._lifecycle.describe(descriptor.name, descriptor.version)
            raise CapabilityDisabled(
                f"{descriptor.qualified_name} has been administratively disabled"
                + (f": {state.reason}" if state.reason else "."),
                capability=descriptor.name,
                version=descriptor.version,
                updated_by=state.updated_by,
            )

        validated = self._validate(descriptor, request)

        if descriptor.permissions.requires_approval:
            # Fails closed rather than executing. This surface's own gate does not run a mutating
            # action on a hunch — it always stops here and requires a real, separate decision
            # before `_execute_and_record` is ever reached for an approval-gated capability. Two
            # distinct routes exist to satisfy that decision (both real, neither a shortcut around
            # the other): the conversational graph's own checkpointed LangGraph interrupt()
            # (ADR-005's original mechanism, untouched), or — for a caller reaching this host
            # directly, e.g. the capability API — A.6's `execute_approved()` below, driven by a
            # persisted `ApprovalStore` record. `create_pending` returning `None` (the
            # `NullApprovalStore` default) means this host has no persistence wired up, so this
            # falls back to ADR-005's original, permanent refusal — never a broken half-state.
            pending = await self._approvals.create_pending(
                tenant_id=ctx.tenant_id,
                capability_name=descriptor.name,
                capability_version=descriptor.version,
                payload=validated.payload,
                connection_id=ctx.connection_id,
                requested_by=ctx.user_id,
                correlation_id=ctx.correlation_id,
            )
            if pending is None:
                raise ApprovalRequired(
                    f"{descriptor.qualified_name} requires human approval and cannot be invoked "
                    "directly. Send it as a conversation turn with \"action\": true, then approve "
                    "via POST /api/v2/conversations/{conversation_id}/messages/{turn_id}/approval.",
                    capability=descriptor.name,
                )
            raise ApprovalRequired(
                f"{descriptor.qualified_name} requires human approval before it can execute. "
                f"Approve or reject via POST /api/v2/capabilities/approvals/{pending.approval_id}/decide.",
                capability=descriptor.name,
                approval_id=pending.approval_id,
            )

        return await self._execute_and_record(descriptor, capability, validated, ctx)

    async def decide_approval(
        self, approval_id: str, ctx: CapabilityContext, *, approved: bool, reason: str | None
    ) -> ApprovalRecord:
        """A human decision on a pending approval — the route-facing half of A.6, separate from
        `execute_approved()` so a rejection never has to pretend it's an execution attempt.
        Authorization mirrors `invoke()`'s own check: the decider needs the SAME `required_roles`
        the capability itself demands, not a separate approver-only role — this platform's role
        vocabulary (`org_admin`/`org_viewer`) has no such distinction, and the conversational
        approval flow makes the identical trade-off (a user can approve their own conversational
        request), so this does not introduce a weaker posture than what already exists.
        """
        record = await self._approvals.get(approval_id)
        if record is None or record.tenant_id != ctx.tenant_id:
            # Worded identically whether unknown or cross-tenant — see execute_approved()'s
            # matching comment for why.
            raise CapabilityNotFound(f"No approval record {approval_id!r}.", approval_id=approval_id)

        descriptor = self._registry.describe(record.capability_name, record.capability_version)
        if not is_authorized(descriptor, ctx.roles):
            raise PermissionDenied(
                f"This token's roles do not permit deciding approvals for {descriptor.qualified_name}.",
                required_roles=descriptor.permissions.required_roles,
            )

        try:
            return await self._approvals.decide(
                approval_id, approved=approved, decided_by=ctx.user_id or "unknown", reason=reason
            )
        except ValueError as exc:
            # ApprovalStore.decide() raises ValueError for "already decided" — a real, expected
            # caller mistake (double submission), not a host bug, so it is translated to the
            # fabric's typed vocabulary rather than escaping as a raw ValueError.
            raise InvalidCapabilityInput(str(exc), approval_id=approval_id) from exc

    async def execute_approved(self, approval_id: str, ctx: CapabilityContext) -> CapabilityResult:
        """The other half of A.6: runs a capability whose approval-gate has already been satisfied
        by a real human decision recorded via `ApprovalStore` (see `POST
        /api/v2/capabilities/approvals/{approval_id}/decide`). Never called for the conversational
        path — that flow resumes the paused LangGraph thread directly and never touches
        `CapabilityHost` for its approval-gated actions at all (confirmed:
        `governance_gate.py` calls LangGraph's `interrupt()` itself).

        Execution runs under a context rebuilt from the *original requester* (`record.requested_by`
        as `user_id`, `record.connection_id`), not the decider — a mutating action approved by
        someone else is still fundamentally the original requester's action; the decider's
        identity is preserved separately as `record.decided_by` for audit, not substituted in as
        the actor. `roles=[]` is safe here: authorization was already enforced once, in `invoke()`,
        before this approval was ever created — `execute_approved` does not re-run
        `is_authorized()` because a capability's own `execute()` never reads `ctx.roles` itself
        (enforcement lives entirely in the host, per this module's own contract).
        """
        record = await self._approvals.get(approval_id)
        if record is None:
            raise CapabilityNotFound(f"No approval record {approval_id!r}.", approval_id=approval_id)
        if record.tenant_id != ctx.tenant_id:
            # Worded identically to "not found" — confirming or denying that an approval_id
            # belongs to another tenant is itself information a caller should not get.
            raise CapabilityNotFound(f"No approval record {approval_id!r}.", approval_id=approval_id)
        if record.status != "approved":
            raise InvalidCapabilityInput(
                f"Approval {approval_id!r} is {record.status!r}, not 'approved' — it cannot be executed.",
                approval_id=approval_id,
                status=record.status,
            )

        capability: Capability = self._registry.resolve(record.capability_name, record.capability_version)
        descriptor = capability.descriptor

        execution_ctx = CapabilityContext(
            tenant_id=record.tenant_id,
            user_id=record.requested_by,
            roles=[],
            actor_type="user",
            correlation_id=record.correlation_id or ctx.correlation_id,
            connection_id=record.connection_id,
        )
        validated = self._validate(descriptor, CapabilityRequest(payload=record.payload))
        result = await self._execute_and_record(descriptor, capability, validated, execution_ctx)
        await self._approvals.mark_executed(approval_id)
        return result

    async def _execute_and_record(
        self,
        descriptor: CapabilityDescriptor,
        capability: Capability,
        validated: CapabilityRequest,
        ctx: CapabilityContext,
    ) -> CapabilityResult:
        """The one execution tail both `invoke()` (non-approval-gated capabilities) and
        `execute_approved()` (approval-gated ones, post-decision) share — audit/timeout/error
        handling exists in exactly one place, so the two callers can never drift on what "ran" or
        "was recorded" means."""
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
        than each capability re-deriving them.

        `mode="json"` is required, not cosmetic: this coerced payload is what `_record_invoked`
        logs into the audit trail's JSONB `details` column. A non-JSON-primitive field (e.g. a
        `datetime`, first introduced by claims.list_recent's `since`) surviving as a raw Python
        object here crashes that insert — found live, not hypothetical."""
        try:
            parsed = descriptor.input_model.model_validate(request.payload)
        except Exception as exc:
            raise InvalidCapabilityInput(
                f"Payload does not match {descriptor.qualified_name}'s input contract: {exc}",
                capability=descriptor.name,
            ) from exc
        return request.model_copy(update={"payload": parsed.model_dump(mode="json")})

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
                    "payload": _redact(request.payload, phi_capability=descriptor.permissions.requires_phi_access),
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

_LONG_TEXT_THRESHOLD = 200
"""Above this length, a string is treated as free-form prose (a clinical note, a pasted document)
rather than a short structured value (a token, an id, a code, a short business phrase) — see
`_redact`'s `phi_capability` parameter. Chosen to comfortably clear every short structured value
this codebase's capabilities actually pass (tokens, UUIDs, dataset/claim ids, column names) while
still catching a real note-shaped paragraph."""


def _hash_long_text(value: str) -> dict[str, Any]:
    return {
        "redacted": "long_text",
        "length": len(value),
        "sha256": hashlib.sha256(value.encode()).hexdigest(),
    }


def _redact_value(value: Any, *, phi_capability: bool) -> Any:
    """Recurses into dicts/lists so a PHI-shaped string nested at any depth (e.g. inside
    `data.confirm_phi_classification`'s `classifications` list) still gets scrubbed, not just
    top-level fields."""
    if isinstance(value, dict):
        return _redact(value, phi_capability=phi_capability)
    if isinstance(value, list):
        return [_redact_value(item, phi_capability=phi_capability) for item in value]
    if isinstance(value, str):
        if phi_capability and len(value) > _LONG_TEXT_THRESHOLD:
            return _hash_long_text(value)
        return redact_free_text(value)
    return value


def _redact(payload: dict[str, Any], *, phi_capability: bool = False) -> dict[str, Any]:
    """Audit rows are read during investigations and are append-only by design — a secret or a raw
    PHI-shaped value written into one cannot be deleted afterwards. Three layers, not one:

    1. Field names matching a credential marker (`_SENSITIVE_KEYS`) are dropped entirely — the
       original behavior, unchanged.
    2. Every remaining string value, at any nesting depth, is passed through the same
       `redact_free_text` regex backstop (email/Nigerian phone/NIN-BVN/date shapes) that
       `PhiRedactingConnector` already uses to scrub connector narrative text (ADR-011). This
       matters here specifically because capability *input* payloads never go through
       `PhiRedactingConnector` at all — that wrapper only protects a `Connector.query()` result,
       never what a caller sends into `collaboration.clinical_specialist_opinion`,
       `cdi.terminology_lookup`, or any other capability that takes free-text input. Without this,
       a caller typing a patient's NIN or phone number directly into such a payload would sit in
       this table, unredacted, forever.
    3. `phi_capability=True` (from `descriptor.permissions.requires_phi_access` — set on a
       capability that genuinely touches PHI, not just any capability) additionally replaces any
       string LONGER than `_LONG_TEXT_THRESHOLD` with `_hash_long_text`'s length+hash summary
       instead of layer 2's regex scrub alone. Layer 2's regex only catches structural PII patterns
       — a name or diagnosis in plain prose passes straight through it — so for a capability whose
       whole payload shape is free-form prose (a clinical note, not a token/id/short code), regex
       alone was leaving the actual highest-risk content (names, narrative clinical detail)
       sitting in this table forever. This still preserves real audit value — capability invoked,
       when, by whom, how much content, and a hash that can confirm a specific text was submitted
       if the original is available elsewhere to check against — without this table becoming a
       permanent, undeletable copy of the content itself. Deliberately length-gated rather than
       applied to every string on a PHI-touching capability: a reidentify token, a dataset id, a
       column name are all short, structured, and already-safe values whose audit visibility this
       must not quietly destroy as a side effect of protecting free text (see ADR-011's 2026-08-06
       update for the incident that prompted this).

    Same honest limitation on layer 2 as everywhere else this regex backstop is used: pattern-shaped
    identifiers only, not real NER. Layer 3 is what actually closes that gap for the capabilities
    it applies to, at the cost of the original text no longer being recoverable from this table at
    all — a deliberate tradeoff, not an oversight (see docs/platform/adr/ADR-011's discussion of
    this exact decision).
    """
    redacted: dict[str, Any] = {}
    for key, value in payload.items():
        if any(marker in key.lower() for marker in _SENSITIVE_KEYS):
            redacted[key] = _REDACTED
        else:
            redacted[key] = _redact_value(value, phi_capability=phi_capability)
    return redacted
