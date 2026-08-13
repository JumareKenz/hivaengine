"""
GDPR Art. 17 / NDPA right-to-erasure: redacts identifying content on `audit_events` rows for a
specific actor without breaking the hash chain (app/governance/audit.py). `audit_events` is
genuinely append-only from the app's perspective (`hiva_orchestrator_app` has UPDATE/DELETE
revoked — see the grants migration), so this connects as the owner role instead, exactly like
`scripts/setup_checkpointer.py` and `test_audit_chain.py`'s tampering test both already do for
other owner-only operations against this table.

Tombstoning, not deleting: overwrites `actor_id`/`details` on matching rows with a redaction
marker, then recomputes `row_hash` for every row in the tenant's chain from the earliest matching
row onward (`prev_hash` links every row, so any row after a changed one needs its hash rederived
too) — using the exact canonicalization `app/governance/audit.py::_row_hash` uses, so the result
is indistinguishable in format from a chain that was never tampered with, and `verify_chain()`
still returns valid.
"""

import json
import uuid

import psycopg

from app.core.config import settings
from app.governance.audit import _row_hash

_REDACTED_ACTOR = "[erased]"
_REDACTED_DETAILS = {"_erased": True}


async def tombstone_actor(tenant_id: uuid.UUID, actor_id: str) -> int:
    """Redacts every audit_events row for (tenant_id, actor_id) and re-derives the hash chain
    forward from the first matching row. Returns the count of rows whose actor_id matched (not
    the total rows whose hash was recomputed, which includes every later row regardless of
    actor — recomputation is a side effect of chain repair, not itself an erasure)."""
    async with await psycopg.AsyncConnection.connect(settings.CHECKPOINTER_SETUP_DSN) as conn:
        async with conn.cursor() as cur:
            # Same tenant-scoped advisory lock record()/verify_chain() use, so a concurrent
            # record() call can never read a half-rewritten chain.
            await cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (str(tenant_id),))

            await cur.execute(
                """
                SELECT event_id, seq, actor_type, actor_id, action, resource_type, resource_id,
                       details, prev_hash
                FROM audit_events
                WHERE tenant_id = %s
                ORDER BY seq ASC
                """,
                (str(tenant_id),),
            )
            rows = await cur.fetchall()

            tombstoned_count = 0
            first_changed_index = None
            redacted_rows = []
            for idx, row in enumerate(rows):
                event_id, seq, actor_type, row_actor_id, action, resource_type, resource_id, details, prev_hash = row
                if row_actor_id == actor_id:
                    row_actor_id = _REDACTED_ACTOR
                    details = _REDACTED_DETAILS
                    tombstoned_count += 1
                    if first_changed_index is None:
                        first_changed_index = idx
                redacted_rows.append(
                    [event_id, seq, actor_type, row_actor_id, action, resource_type, resource_id, details, prev_hash]
                )

            if first_changed_index is None:
                return 0

            # The first changed row's own prev_hash is untouched by redaction (it commits to the
            # PRIOR row, which wasn't modified), so it's exactly the correct starting point —
            # no need to look further back.
            expected_prev = redacted_rows[first_changed_index][8]

            updates = []
            for idx in range(first_changed_index, len(redacted_rows)):
                event_id, seq, actor_type, row_actor_id, action, resource_type, resource_id, details, _old_prev = redacted_rows[idx]
                payload = {
                    "tenant_id": str(tenant_id),
                    "actor_type": actor_type,
                    "actor_id": row_actor_id,
                    "action": action,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "details": details,
                    "prev_hash": expected_prev,
                }
                new_row_hash = _row_hash(payload)
                updates.append((event_id, row_actor_id, details, expected_prev, new_row_hash))
                expected_prev = new_row_hash

            for event_id, row_actor_id, details, prev_hash, row_hash in updates:
                await cur.execute(
                    """
                    UPDATE audit_events
                    SET actor_id = %s, details = %s, prev_hash = %s, row_hash = %s
                    WHERE event_id = %s
                    """,
                    (row_actor_id, json.dumps(details), prev_hash, row_hash, event_id),
                )

        await conn.commit()

    return tombstoned_count
