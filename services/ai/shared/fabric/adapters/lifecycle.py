"""
`LifecycleStore` implementations that ship with the fabric.

`NullLifecycleStore` matches `NullEventPublisher`'s precedent: a host that hasn't wired up
Postgres-backed lifecycle management should behave exactly as it did before this feature existed —
everything enabled, nothing to describe — rather than requiring every construction site to remember
to pass one, or `CapabilityHost` needing a None-check scattered through its invocation logic.
"""

from shared.fabric.ports import LifecycleState


class NullLifecycleStore:
    """Everything is always enabled. The default for any host that hasn't opted into
    Postgres-backed lifecycle admin — tests, local development, or a future non-orchestrator host."""

    async def is_enabled(self, name: str, version: str) -> bool:
        return True

    async def enabled_versions(self, name: str, versions: list[str]) -> set[str]:
        return set(versions)

    async def set_enabled(
        self, name: str, version: str, enabled: bool, *, actor_id: str, reason: str | None = None
    ) -> None:
        raise NotImplementedError(
            "NullLifecycleStore is read-only by design (always enabled, nothing to persist). "
            "A host that needs enable/disable must wire up a real LifecycleStore, e.g. "
            "PostgresLifecycleStore, rather than silently discarding an admin's action."
        )

    async def describe(self, name: str, version: str) -> LifecycleState:
        return LifecycleState(capability_name=name, capability_version=version, enabled=True)
