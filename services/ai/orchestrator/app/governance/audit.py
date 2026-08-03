"""
The hash chain app/models/audit.py's docstring promises: each row's `row_hash` commits to its
own fields plus the previous row's `row_hash`, so altering or deleting a past event (even with
raw DB access, bypassing the app entirely) breaks the chain from that point forward — detectable
by `verify_chain`, not just asserted. Preserves the tamper-evidence property from admin_chat's
`query_audit_log` chain rather than building a second, uncoordinated audit mechanism.

Writing is deliberately serialized per tenant via a Postgres transaction-scoped advisory lock
(`pg_advisory_xact_lock`, auto-released at commit/rollback): without it, two concurrent requests
for the same tenant could both read the same "last" row_hash as their prev_hash and each insert a
row pointing at it, forking the chain — which would silently defeat the whole point of chaining.
"""

import hashlib
import json
import uuid
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditEvent

_GENESIS_HASH = "genesis"


def _row_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        tenant_id: uuid.UUID,
        actor_type: str,
        actor_id: str,
        action: str,
        resource_type: str | None = None,
        resource_id: str | None = None,
        details: dict | None = None,
    ) -> AuditEvent:
        # Advisory lock key is derived from the tenant UUID text — scoped to this transaction,
        # so it's released automatically whenever the caller commits/rolls back (no separate
        # unlock call needed, and no risk of leaking a held lock on an exception).
        await self.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": str(tenant_id)})

        stmt = (
            select(AuditEvent.row_hash)
            .where(AuditEvent.tenant_id == tenant_id)
            .order_by(AuditEvent.seq.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        prev_hash = result.scalar_one_or_none() or _GENESIS_HASH

        details = details or {}
        payload = {
            "tenant_id": str(tenant_id),
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "details": details,
            "prev_hash": prev_hash,
        }
        row_hash = _row_hash(payload)

        event = AuditEvent(
            tenant_id=tenant_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details,
            prev_hash=prev_hash,
            row_hash=row_hash,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def verify_chain(self, tenant_id: uuid.UUID) -> tuple[bool, str | None]:
        """Recomputes every row's hash from its stored fields and confirms it both matches the
        stored `row_hash` and correctly chains to the next row's `prev_hash`. Returns
        (is_valid, first_broken_event_id_or_None) — the actual point of hash-chaining an audit
        log is being able to answer "has this been tampered with," not just writing hashes."""
        stmt = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id).order_by(AuditEvent.seq.asc())
        result = await self.session.execute(stmt)
        events = list(result.scalars().all())

        expected_prev = _GENESIS_HASH
        for event in events:
            payload = {
                "tenant_id": str(event.tenant_id),
                "actor_type": event.actor_type,
                "actor_id": event.actor_id,
                "action": event.action,
                "resource_type": event.resource_type,
                "resource_id": event.resource_id,
                "details": event.details,
                "prev_hash": event.prev_hash,
            }
            if event.prev_hash != expected_prev or _row_hash(payload) != event.row_hash:
                return False, str(event.event_id)
            expected_prev = event.row_hash

        return True, None

    async def query_events(
        self,
        tenant_id: uuid.UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        actor_id: str | None = None,
        resource_type: str | None = None,
        action: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        """Read path for compliance.access_report (app/fabric/compliance.py) — never used for
        tamper-evidence itself (that's verify_chain's job), just filtered browsing of a tenant's own
        history. Ordered by `seq` DESC (the real monotonic ordering key, same reasoning as
        `record`'s own prev_hash lookup — never `created_at`, which can tie within one transaction)
        so the most recent events come first, matching how an access report is actually read."""
        stmt = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
        if since is not None:
            stmt = stmt.where(AuditEvent.created_at >= since)
        if until is not None:
            stmt = stmt.where(AuditEvent.created_at <= until)
        if actor_id is not None:
            stmt = stmt.where(AuditEvent.actor_id == actor_id)
        if resource_type is not None:
            stmt = stmt.where(AuditEvent.resource_type == resource_type)
        if action is not None:
            stmt = stmt.where(AuditEvent.action == action)
        stmt = stmt.order_by(AuditEvent.seq.desc()).limit(limit)

        result = await self.session.execute(stmt)
        return list(result.scalars().all())
