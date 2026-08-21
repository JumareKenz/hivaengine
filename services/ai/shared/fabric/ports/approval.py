"""
Capability-API-native human approval, as a port (ADR-005's own "Revisit when": the right fix for
a capability needing approval-gated invocation outside a conversation is to make the existing
gate reachable from the capability API, not build a second one). Mirrors `LifecycleStore`'s shape:
a narrow Protocol here, a real Postgres-backed implementation in the host
(`app/fabric/adapters.py::PostgresApprovalStore`).

This is deliberately NOT a second gate competing with the conversational LangGraph
`interrupt()`/`governance_gate.py` flow — the two protect disjoint entry points.
`CapabilityHost.invoke()` (this port) is reached only by the direct capability API and workflow
composition; the conversational graph's mutating actions never call `CapabilityHost.invoke()` at
all (confirmed directly: `governance_gate.py` calls LangGraph's `interrupt()` itself, with zero
reference to `CapabilityHost`). Before this port existed, the capability-API path had no way to
complete an approval-gated action whatsoever — `invoke()` raised `ApprovalRequired` unconditionally
and permanently. This port is what that path had *zero* of, not an alternative to what the
conversational path already has.
"""

from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel

ApprovalStatus = Literal["pending", "approved", "rejected", "executed"]


class ApprovalRecord(BaseModel):
    """The full record of one approval-gated invocation attempt, from request to decision to
    (eventually) execution. `payload` is the already-validated request that will actually run once
    approved — captured at request time so the decider (and the eventual execution) sees exactly
    what was asked for, not a payload re-submitted and potentially altered at decision time."""

    approval_id: str
    tenant_id: str
    capability_name: str
    capability_version: str
    payload: dict[str, Any]
    connection_id: str | None = None
    requested_by: str | None = None
    correlation_id: str | None = None
    status: ApprovalStatus
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None
    created_at: datetime


@runtime_checkable
class ApprovalStore(Protocol):
    async def create_pending(
        self,
        *,
        tenant_id: str,
        capability_name: str,
        capability_version: str,
        payload: dict[str, Any],
        connection_id: str | None,
        requested_by: str | None,
        correlation_id: str | None,
    ) -> ApprovalRecord | None:
        """Persists a new pending approval and returns it. Called once per first attempt to invoke
        an approval-gated capability through the capability API — never for the conversational
        path, which has its own, separate mechanism.

        Returns `None` when this store doesn't actually persist anything (`NullApprovalStore`) —
        the host falls back to today's original unconditional-raise behavior in that case, rather
        than treating `None` as an error."""
        ...

    async def get(self, approval_id: str) -> ApprovalRecord | None:
        """None for an unknown id — the caller decides whether that's fatal (it is, for both
        `decide()` callers and `CapabilityHost.execute_approved()`)."""
        ...

    async def decide(self, approval_id: str, *, approved: bool, decided_by: str, reason: str | None) -> ApprovalRecord:
        """Records a human decision. Raises if the record is not `pending` — a decision can only
        ever be made once; re-deciding an already-decided approval is a caller bug, not a valid
        state transition, and silently allowing it would let a rejected action be quietly flipped
        to approved by a second call."""
        ...

    async def mark_executed(self, approval_id: str) -> None:
        """Called once execution actually completes after an approval — the terminal state, so a
        second attempt to execute the same approval_id (e.g. a retried request) is rejected rather
        than silently running the mutating action twice."""
        ...
