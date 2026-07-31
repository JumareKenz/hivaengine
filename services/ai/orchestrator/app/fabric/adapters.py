"""
Concrete implementations of the fabric's ports, backed by what the orchestrator already has.

Both adapters here are thin on purpose. The valuable machinery — the hash-chained append-only audit
log with `verify_chain`, and the Fernet-encrypted per-tenant credential store — already exists and is
already exercised in production paths. Re-implementing either behind the new port would create a
second source of truth; forwarding to them means the capability surface inherits guarantees that were
built and verified before it existed.
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.governance.audit import AuditRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver
from shared.fabric.ports import AuditRecord, ResolvedSecret

logger = logging.getLogger("hiva.fabric.adapters")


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


class ConnectionSecretResolver:
    """Satisfies `SecretResolver` using the existing per-tenant encrypted connection store.

    `ConnectionCredentialResolver` is constructed per connector type, so one instance is built and
    cached per `key` here rather than per call — the resolver itself holds no request state, only the
    connector type it resolves for.
    """

    def __init__(self) -> None:
        self._resolvers: dict[str, ConnectionCredentialResolver] = {}

    async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
        resolver = self._resolvers.get(key)
        if resolver is None:
            resolver = self._resolvers[key] = ConnectionCredentialResolver(connector_type=key)

        resolved = await resolver.resolve(tenant_id)
        return ResolvedSecret(secret=resolved.secret, config=resolved.config)
