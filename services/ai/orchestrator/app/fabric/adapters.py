"""
Concrete implementations of the fabric's ports, backed by what the orchestrator already has.

Both adapters here are thin on purpose. The valuable machinery — the hash-chained append-only audit
log with `verify_chain`, and the Fernet-encrypted per-tenant credential store — already exists and is
already exercised in production paths. Re-implementing either behind the new port would create a
second source of truth; forwarding to them means the capability surface inherits guarantees that were
built and verified before it existed.
"""

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session
from app.governance.audit import AuditRepository
from app.repositories.capability_state_repo import CapabilityStateRepository
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver
from shared.fabric.ports import ApprovalRecord, AuditRecord, LifecycleState, ResolvedSecret

logger = logging.getLogger("hiva.fabric.adapters")


async def resolve_internal_tenant_id(external_org_id: str) -> str | None:
    """Translates the external `org_id` JWT claim into this service's internal tenant UUID.

    Two tenant identifiers coexist in this codebase and conflating them is the single easiest
    mistake to make here, so it is worth being explicit about which is which:

    - `CapabilityContext.tenant_id` carries the **external** `org_id` claim minted by
      chatbot_platform. That is the platform-level tenant identity, and it is what audit records
      and events are keyed on.
    - `ConnectorContext.tenant_id` carries the **internal** tenant UUID. `conversations.py` puts
      `str(tenant.tenant_id)` into graph state, and `ConnectionCredentialResolver.resolve` calls
      `uuid.UUID(tenant_id)` on it, so every connector already assumes the internal form.

    Passing the external id where the internal one is expected raises `ValueError: badly formed
    hexadecimal UUID string` deep inside the connector — which surfaces to the caller as an
    unhelpful "connector could not be reached". Found by running the capability API end-to-end;
    no unit test with a fake connector would have caught it, because a fake connector does not
    parse the id.

    Read-only (`get_by_...`, not `get_or_create_by_...`): asking whether a tenant has a connection
    must never create a tenant row as a side effect. Returns None when the tenant is unknown, and
    the caller decides what that means.
    """
    async with async_session() as session:
        tenant = await TenantRepository(session).get_by_chatbot_platform_org_id(external_org_id)
    return str(tenant.tenant_id) if tenant else None


async def resolve_connection_type(connection_id: str) -> str | None:
    """Looks up which `connector_type` a specific registered connection actually is, for
    `ConnectorCapability`'s `supported_connector_types` enforcement.

    Deliberately by `connection_id` alone (no tenant check here): `ConnectionRepository.get`
    returns the row or nothing, full stop. Whether that connection belongs to the calling
    tenant at all is a question the connector itself already answers correctly (the DHIS2/SQL
    query will simply fail against a wrong tenant's connection under real credentials) — this
    function exists only to catch the narrower, cheaper-to-catch-early mistake of "the caller
    picked a connection of the wrong *kind* for this capability", before spending a real
    upstream call finding that out.

    Returns None for an unknown id; the caller decides whether that is fatal.
    """
    try:
        parsed_id = uuid.UUID(connection_id)
    except ValueError:
        return None

    async with async_session() as session:
        connection = await ConnectionRepository(session).get(parsed_id)
    return connection.connector_type if connection else None


async def list_tenant_connections(external_org_id: str) -> dict[str, list[dict]]:
    """Layer 4: LLM Ad Hoc Connection Disambiguation — every one of a tenant's real registered
    connections, grouped by `connector_type`, for the selection catalogue to offer the LLM when a
    connector-backed capability/workflow has more than one candidate connection.

    Mirrors `resolve_internal_tenant_id`'s exact pattern: external org_id -> internal tenant UUID,
    one query, close. Groups client-side rather than issuing one type-filtered query per type —
    `ConnectionRepository.list_for_tenant` has no type filter today, and a tenant's connection
    count is small enough that grouping a single already-fetched list in Python is simpler than
    adding a new repository method for this alone. Returns `{}` for an unknown tenant (mirrors
    `resolve_internal_tenant_id`'s own "let the caller decide what that means" contract) — never
    raises for a merely-absent tenant.
    """
    async with async_session() as session:
        tenant = await TenantRepository(session).get_by_chatbot_platform_org_id(external_org_id)
        if tenant is None:
            return {}
        connections = await ConnectionRepository(session).list_for_tenant(tenant.tenant_id)

    grouped: dict[str, list[dict]] = {}
    for conn in connections:
        grouped.setdefault(conn.connector_type, []).append(
            {"connection_id": str(conn.connection_id), "display_name": conn.display_name}
        )
    return grouped


async def get_connection_display_name(connection_id: str) -> str | None:
    """Layer 4's transparency backstop: the human-readable name of a specific connection, for
    annotating a final response with "(Answered using connection: '<name>')" whenever a
    `connection_id` override resolved a genuine ambiguity. Mirrors `resolve_connection_type`'s
    exact by-id-lookup shape (no tenant check here for the same reason that function has none —
    this only ever runs against an id the guardrail already validated came from THIS tenant's own
    connection list). Returns None for an unknown/malformed id; the caller decides whether that's
    fatal (it isn't — the annotation is simply omitted)."""
    try:
        parsed_id = uuid.UUID(connection_id)
    except ValueError:
        return None

    async with async_session() as session:
        connection = await ConnectionRepository(session).get(parsed_id)
    return connection.display_name if connection else None


class PostgresAuditSink:
    """Satisfies `AuditSink` by forwarding to the existing `AuditRepository`.

    Two details worth stating, because both are easy to get wrong later:

    - `AuditRepository.record` takes the internal tenant UUID, while `CapabilityContext.tenant_id`
      carries the external `org_id` claim minted by chatbot_platform. The translation goes through
      `TenantRepository.get_or_create_by_chatbot_platform_org_id` — the same identity-bridge call
      `conversations.py` already makes — so a capability audit row lands against the same tenant row
      as everything else instead of forking a parallel identity. Create-on-first-sight is that
      repository's established, documented behaviour (see its docstring); resolving audit differently
      would mean an authenticated tenant could invoke a capability successfully and then fail only at
      the audit write, which is the worst possible place to discover a missing bridge row.
    - `correlation_id` is folded into `details` rather than given a column. The `audit_events` table
      is append-only by grant (`REVOKE UPDATE, DELETE`), and a schema migration against a live
      hash-chained table is a materially riskier change than nesting one field — which the chain
      covers anyway, since `details` is part of each row's hash.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._audit = AuditRepository(session)
        self._tenants = TenantRepository(session)

    async def record(self, record: AuditRecord) -> None:
        tenant = await self._tenants.get_or_create_by_chatbot_platform_org_id(record.tenant_id)

        details = dict(record.details)
        if record.correlation_id:
            details["correlation_id"] = record.correlation_id

        await self._audit.record(
            tenant_id=tenant.tenant_id,
            actor_type=record.actor_type,
            actor_id=record.actor_id,
            action=record.action,
            resource_type=record.resource_type,
            resource_id=record.resource_id,
            details=details,
        )
        # Commit here rather than leaving it to the route, for two reasons that only showed up when
        # this was run end-to-end (the rows were silently absent afterwards):
        #
        # 1. `AuditRepository.record` flushes but does not commit, and `get_db` does not commit
        #    either — every existing route commits explicitly. A flushed-but-uncommitted audit row
        #    is rolled back when the session closes, so "durably append" was not being honoured.
        # 2. The failure path must persist too. A capability that raises propagates an exception
        #    through the route, which then never reaches any commit — meaning precisely the
        #    invocations most worth having evidence of would be the ones with none.
        #
        # Committing mid-request is safe here: the only other pending work in a capability request
        # is the tenant bridge row this method just resolved, which should persist with it. The
        # advisory lock the repository takes is transaction-scoped and is released by this commit,
        # which is the intended lifetime.
        await self._session.commit()


class ConnectionSecretResolver:
    """Satisfies `SecretResolver` using the existing per-tenant encrypted connection store.

    Two impedance mismatches with `ConnectionCredentialResolver` are reconciled here, and both were
    found by running this end-to-end rather than by reading the code:

    1. **Identity.** `ConnectionCredentialResolver.resolve` calls `uuid.UUID(tenant_id)` — it expects
       the *internal* tenant UUID. `CapabilityContext.tenant_id` carries the external `org_id` claim
       from the JWT. Passing one where the other is expected raised `ValueError: badly formed
       hexadecimal UUID string`, which surfaced to the caller as a 500 instead of an actionable 403.
       The lookup is read-only (`get_by_...`, not `get_or_create_by_...`) on purpose: asking whether
       a tenant has a credential must not create a tenant row as a side effect.
    2. **Absence.** That resolver raises `RuntimeError` when nothing is configured, while the
       `SecretResolver` port specifies returning an empty `ResolvedSecret` — deciding whether absence
       is fatal belongs to the caller, since a capability may have a legitimate unauthenticated path.
       Translated here rather than by changing the existing resolver, whose raising behaviour the
       connectors already depend on.

    Its own short-lived session is opened for the identity lookup, matching
    `ConnectionCredentialResolver`'s documented reasoning: this is reached from inside a capability,
    below any request-scoped session, and threading an `AsyncSession` down that far for one lookup
    would put a live connection into paths that must stay checkpoint-serializable.
    """

    def __init__(self) -> None:
        self._resolvers: dict[str, ConnectionCredentialResolver] = {}

    async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
        async with async_session() as session:
            tenant = await TenantRepository(session).get_by_chatbot_platform_org_id(tenant_id)

        if tenant is None:
            return ResolvedSecret()

        resolver = self._resolvers.get(key)
        if resolver is None:
            # Constructed per connector type and cached: it holds no request state, only the
            # connector type it resolves for.
            resolver = self._resolvers[key] = ConnectionCredentialResolver(connector_type=key)

        try:
            resolved = await resolver.resolve(str(tenant.tenant_id))
        except RuntimeError:
            return ResolvedSecret()

        return ResolvedSecret(secret=resolved.secret, config=resolved.config)


class PostgresLifecycleStore:
    """Satisfies `LifecycleStore` using the `capability_states` table.

    Every method opens and commits its own short-lived session, matching `ConnectionSecretResolver`
    and `PostgresAuditSink`'s existing pattern — `is_enabled` is checked on every invocation, from
    inside `CapabilityHost.invoke`, before a request-scoped session may even exist for a non-HTTP
    caller, so requiring one be threaded in isn't an option.

    Deliberately NOT mirrored into the tenant-scoped `audit_events` hash chain. That chain's schema
    (`AuditRecord.tenant_id`, resolved by `PostgresAuditSink` via
    `TenantRepository.get_or_create_by_chatbot_platform_org_id`) assumes every audited action
    belongs to exactly one real tenant — a platform-wide admin action, by definition, does not.
    Forcing one through with a sentinel `tenant_id` like `"platform"` would silently create a fake
    row in the `tenants` table via that repository's real get-or-create behavior, corrupting a
    table meant only for real chatbot_platform orgs — worse than the gap it would be papering over.
    `capability_states.updated_by`/`.reason`/`.updated_at` is the actual, honest durable record of
    who changed what and why for this class of action; it does not pretend to be hash-chained.
    """

    async def is_enabled(self, name: str, version: str) -> bool:
        async with async_session() as session:
            state = await CapabilityStateRepository(session).get(name, version)
        return state is None or state.enabled  # no record => enabled; see lifecycle.py's docstring

    async def enabled_versions(self, name: str, versions: list[str]) -> set[str]:
        async with async_session() as session:
            disabled = await CapabilityStateRepository(session).disabled_versions(name)
        return set(versions) - disabled

    async def set_enabled(
        self, name: str, version: str, enabled: bool, *, actor_id: str, reason: str | None = None
    ) -> None:
        async with async_session() as session:
            await CapabilityStateRepository(session).set_enabled(
                name, version, enabled, actor_id=actor_id, reason=reason
            )
            await session.commit()

    async def describe(self, name: str, version: str) -> LifecycleState:
        async with async_session() as session:
            state = await CapabilityStateRepository(session).get(name, version)

        if state is None:
            return LifecycleState(capability_name=name, capability_version=version, enabled=True)

        return LifecycleState(
            capability_name=state.capability_name,
            capability_version=state.capability_version,
            enabled=state.enabled,
            updated_by=state.updated_by,
            reason=state.reason,
        )


class HostCapabilityInvoker:
    """Satisfies `shared.fabric.ports.CapabilityInvoker` (ADR-008) with a real, fully-governed
    host per inner invocation.

    Each call builds a `CapabilityHost` over the same process-wide registry and event publisher
    the API surface uses, with a *fresh* session-bound audit sink — the same session-scoping
    reasoning `ConnectionSecretResolver` documents above: this is reached from inside a
    capability's execute(), below any request-scoped session, and inner audit rows must commit
    even though the outer request's session is not ours to manage. The commit here is what makes
    "every inner invocation has its own audit pair" durable rather than dependent on the outer
    request's fate — an inner action that ran, ran, whatever the composite decides afterwards.

    Registry and publisher are resolved lazily per call, never at construction: this adapter is
    instantiated *during* registry building (it is handed to composite capabilities as they are
    registered), when `get_capability_registry()` is still mid-construction.
    """

    async def invoke(self, name, request, ctx, *, version=None):
        from app.fabric.host import CapabilityHost
        from app.fabric.registry import get_capability_registry
        from shared.fabric.contracts import CapabilityResult  # noqa: F401  (type of the return)

        async with async_session() as session:
            host = CapabilityHost(
                registry=get_capability_registry(),
                audit_sink=PostgresAuditSink(session),
                events=_process_event_publisher(),
                lifecycle=PostgresLifecycleStore(),
            )
            result = await host.invoke(name, request, ctx, version=version)
            await session.commit()
            return result


def _process_event_publisher():
    """The one the lifespan built, when it exists; Null otherwise (tests, scripts). Stored on the
    events module rather than imported from main to keep this import-cycle-free."""
    from app.fabric import events as events_module
    from shared.fabric.adapters import NullEventPublisher

    return getattr(events_module, "_process_publisher", None) or NullEventPublisher()


class PostgresApprovalStore:
    """Satisfies `ApprovalStore` (A.6) using the `capability_approvals` table.

    Every method opens and commits its own short-lived session, matching
    `ConnectionSecretResolver`/`PostgresAuditSink`'s established pattern — reached from inside
    `CapabilityHost.invoke()`, below any request-scoped session in some callers (e.g.
    `HostCapabilityInvoker`'s inner invocations), so requiring one be threaded in isn't an option
    for every call site.
    """

    async def create_pending(
        self,
        *,
        tenant_id: str,
        capability_name: str,
        capability_version: str,
        payload: dict,
        connection_id: str | None,
        requested_by: str | None,
        correlation_id: str | None,
    ) -> ApprovalRecord:
        from app.models.capability_approval import CapabilityApproval

        row = CapabilityApproval(
            approval_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            capability_name=capability_name,
            capability_version=capability_version,
            payload=payload,
            connection_id=connection_id,
            requested_by=requested_by,
            correlation_id=correlation_id,
            status="pending",
        )
        async with async_session() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return self._to_record(row)

    async def get(self, approval_id: str) -> ApprovalRecord | None:
        from app.models.capability_approval import CapabilityApproval

        async with async_session() as session:
            row = await session.get(CapabilityApproval, approval_id)
        return self._to_record(row) if row is not None else None

    async def decide(
        self, approval_id: str, *, approved: bool, decided_by: str, reason: str | None
    ) -> ApprovalRecord:
        from datetime import datetime, timezone

        from app.models.capability_approval import CapabilityApproval

        async with async_session() as session:
            row = await session.get(CapabilityApproval, approval_id)
            if row is None:
                raise ValueError(f"No approval record {approval_id!r}.")
            if row.status != "pending":
                # A decision is a one-time state transition — re-deciding an already-decided
                # approval (e.g. a double-submitted click) must not silently flip a rejection to
                # an approval or re-run an already-executed mutating action.
                raise ValueError(
                    f"Approval {approval_id!r} is already {row.status!r}; it cannot be decided again."
                )
            row.status = "approved" if approved else "rejected"
            row.decided_by = decided_by
            row.decided_at = datetime.now(timezone.utc)
            row.reason = reason
            await session.commit()
            await session.refresh(row)
            return self._to_record(row)

    async def mark_executed(self, approval_id: str) -> None:
        from app.models.capability_approval import CapabilityApproval

        async with async_session() as session:
            row = await session.get(CapabilityApproval, approval_id)
            if row is None:
                raise ValueError(f"No approval record {approval_id!r}.")
            if row.status != "approved":
                raise ValueError(
                    f"Approval {approval_id!r} is {row.status!r}, not 'approved' — cannot mark executed."
                )
            row.status = "executed"
            await session.commit()

    def _to_record(self, row) -> ApprovalRecord:
        return ApprovalRecord(
            approval_id=row.approval_id,
            tenant_id=row.tenant_id,
            capability_name=row.capability_name,
            capability_version=row.capability_version,
            payload=row.payload,
            connection_id=row.connection_id,
            requested_by=row.requested_by,
            correlation_id=row.correlation_id,
            status=row.status,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
            reason=row.reason,
            created_at=row.created_at,
        )
