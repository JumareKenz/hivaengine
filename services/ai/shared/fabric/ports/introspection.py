"""
Capability introspection as a port — what a Planner needs to know about a capability without
executing it: does it exist, is the caller authorized for it, is it enabled, and what does an
unpinned reference resolve to right now.

These three signatures are copied verbatim from `CapabilityHost`'s existing public methods
(orchestrator/app/fabric/host.py: `describe`, `is_enabled`, `resolves_to`) — not reimplemented.
`CapabilityHost` therefore satisfies this Protocol structurally with zero new adapter code, the
same technique ADR-008 used for `CapabilityInvoker`. A pure `shared/fabric/composition/` package
can depend on this shape without importing the orchestrator's concrete host class.
"""

from typing import Protocol, runtime_checkable

from shared.fabric.contracts.capability import CapabilityDescriptor
from shared.fabric.contracts.context import CapabilityContext


@runtime_checkable
class CapabilityIntrospector(Protocol):
    def describe(self, name: str, version: str | None, ctx: CapabilityContext) -> CapabilityDescriptor:
        """Full descriptor for `name` (optionally pinned to `version`), authorized against
        `ctx.roles`. Raises the same typed error a host's `describe()` raises: not-found for an
        unregistered name, permission-denied (identical wire shape to not-found, deliberately —
        see `CapabilityHost.describe`) for an unauthorized caller."""
        ...

    async def is_enabled(self, name: str, version: str | None = None) -> bool:
        """Administrative lifecycle state for the resolved version."""
        ...

    async def resolves_to(self, name: str) -> str | None:
        """Which version an unpinned reference to `name` resolves to right now, accounting for
        lifecycle. None if nothing enabled remains."""
        ...
