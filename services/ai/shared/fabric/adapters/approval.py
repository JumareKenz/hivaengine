"""
`ApprovalStore` implementations that ship with the fabric.

`NullApprovalStore` matches `NullLifecycleStore`/`NullEventPublisher`'s precedent: a host that
hasn't wired up Postgres-backed approval persistence behaves exactly as it did before this port
existed — `CapabilityHost.invoke()` raises `ApprovalRequired` unconditionally for any
`requires_approval=True` capability, with no `approval_id` to act on. This is not a degraded mode;
it is the entire pre-A.6 behavior, preserved byte-for-byte as the default for any host (tests,
local development, a future non-orchestrator host) that doesn't opt in.
"""


class NullApprovalStore:
    """No approval-gated capability can ever be completed through this store — every method
    signals "not supported" so `CapabilityHost` falls back to its original unconditional raise
    rather than silently pretending persistence exists."""

    async def create_pending(self, **kwargs):
        return None

    async def get(self, approval_id: str):
        return None

    async def decide(self, approval_id: str, *, approved: bool, decided_by: str, reason: str | None):
        raise NotImplementedError(
            "NullApprovalStore cannot record a decision. A host that needs capability-API-native "
            "approval must wire up a real ApprovalStore, e.g. PostgresApprovalStore."
        )

    async def mark_executed(self, approval_id: str) -> None:
        raise NotImplementedError(
            "NullApprovalStore cannot mark an approval executed. A host that needs "
            "capability-API-native approval must wire up a real ApprovalStore."
        )
