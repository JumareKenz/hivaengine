"""
Capability invocation as a port — how a *composite* capability calls the capabilities it declares
in `descriptor.dependencies` without ever holding a capability object.

ADR-006 established the calling convention: a capability that wants a declared dependency goes
through the same `CapabilityHost.invoke()` any top-level caller uses — same authorization, same
lifecycle check, same audit rows, same events, no bypass. ADR-008 adds the missing piece for
capabilities that live in separate packages: they cannot import a host (that would couple them to
one host implementation and invert the dependency direction this layering exists to protect), so
the host injects *this* at registration time instead.

Deliberately identical in shape to `CapabilityHost.invoke` so the orchestrator's adapter is a
session-scoping wrapper, not a translation layer. A test satisfies it with a dict-backed fake in
five lines.
"""

from typing import Protocol, runtime_checkable

from shared.fabric.contracts.capability import CapabilityRequest, CapabilityResult
from shared.fabric.contracts.context import CapabilityContext


@runtime_checkable
class CapabilityInvoker(Protocol):
    async def invoke(
        self,
        name: str,
        request: CapabilityRequest,
        ctx: CapabilityContext,
        *,
        version: str | None = None,
    ) -> CapabilityResult:
        """Invoke `name` on behalf of the caller in `ctx`.

        Implementations MUST route through a real host (authorize → lifecycle → validate →
        audit → execute → audit) — an implementation that resolves a capability object and calls
        `execute()` directly would silently exempt composite internals from governance, which is
        the exact failure mode this port exists to prevent.

        The composite passes its own `ctx` through unchanged, so inner invocations are
        authorized against the *original caller's* roles and share the caller's correlation id —
        a composite run reads as one correlated tree in the audit log."""
        ...
