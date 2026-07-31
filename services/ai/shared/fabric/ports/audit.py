"""
Append-only audit. Deliberately shaped to match the orchestrator's existing `AuditRepository.record`
(app/governance/audit.py) field for field, so adopting it is an adapter that forwards arguments —
not a second, parallel audit mechanism competing with the hash chain that is already the durable
evidence trail.

The port exposes `record` and nothing else. No update, no delete, no "correct a previous entry":
an audit log you can edit through its own interface isn't evidence. Verification
(`AuditRepository.verify_chain`) stays on the adapter, because the fabric core has no business
knowing that the sink behind it happens to be hash-chained.
"""

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class AuditRecord(BaseModel):
    """One thing that happened, attributable to one actor, scoped to one tenant."""

    tenant_id: str
    actor_type: str = "user"  # "user" | "service" | "system"
    actor_id: str
    action: str
    """Past-tense, dotted: `capability.invoked`, `capability.rejected`. Read by humans during an
    investigation, so it names what occurred rather than which function ran."""

    resource_type: str | None = None
    resource_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    correlation_id: str | None = None
    """Joins this row to the log lines, spans, and events from the same invocation. Carried inside
    `details` by the orchestrator adapter, since the existing audit_events table has no dedicated
    column for it and adding one would be a migration against a live append-only table."""


@runtime_checkable
class AuditSink(Protocol):
    async def record(self, record: AuditRecord) -> None:
        """Durably append. Must raise on failure rather than swallowing: a capability invocation
        whose audit row could not be written should fail loudly, because the alternative is an
        action taken with no evidence that it happened."""
        ...
