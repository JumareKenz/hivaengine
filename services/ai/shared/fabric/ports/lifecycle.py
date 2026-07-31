"""
Platform-admin capability lifecycle (enable/disable/rollback) as a port.

Mirrors `AuditSink`/`SecretResolver`'s shape: a narrow Protocol here, a real Postgres-backed
implementation in the host (`app/fabric/adapters.py::PostgresLifecycleStore`). The in-memory
`CapabilityRegistry` stays pure (no Postgres, per ADR-001) — lifecycle state is mutable,
operator-driven, restart-surviving state, which is exactly the kind of concern the fabric core
delegates to a port rather than holding itself.

`is_enabled` returning `True` for a `(name, version)` with no persisted record at all — not
raising, not returning `None` — is the load-bearing default: it is what makes introducing this
port an addition rather than a migration. Every capability that existed before this port did
keeps working identically, because there is nothing to backfill.
"""

from typing import Protocol, runtime_checkable

from pydantic import BaseModel


class LifecycleState(BaseModel):
    """The full record, returned by `describe` for admin tooling. `enabled` alone is what
    `CapabilityHost` checks on every invocation — the rest is context for an operator, not
    something the hot path reads."""

    capability_name: str
    capability_version: str
    enabled: bool
    updated_by: str | None = None
    reason: str | None = None


@runtime_checkable
class LifecycleStore(Protocol):
    async def is_enabled(self, name: str, version: str) -> bool:
        """Checked on every invocation (`CapabilityHost.invoke`) — must be fast. No persisted
        record for `(name, version)` means enabled; see this module's docstring for why that
        default, not the absence check itself, is the actual contract here."""
        ...

    async def enabled_versions(self, name: str, versions: list[str]) -> set[str]:
        """Which of `versions` (all registered versions of `name`, supplied by the host — this
        port has no registry of its own) are currently enabled. One bulk check, not `len(versions)`
        calls to `is_enabled` — this is what `CapabilityHost` uses to resolve an *unpinned*
        invocation to the best *enabled* version (`CapabilityRegistry.resolve_among`), so it runs
        on every unpinned invocation and must not cost one round trip per registered version.
        Same "no record = enabled" default as `is_enabled`: an implementation with no persisted
        state at all should return `set(versions)` unchanged."""
        ...

    async def set_enabled(
        self, name: str, version: str, enabled: bool, *, actor_id: str, reason: str | None = None
    ) -> None:
        """Records an administrative decision. `actor_id` is not optional: a platform-wide toggle
        with no identified actor is an admin action with no accountable owner, which is exactly
        the gap a durable audit trail exists to close."""
        ...

    async def describe(self, name: str, version: str) -> LifecycleState:
        """The full record for one (name, version), including who last changed it and why — what
        an admin route returns after a toggle, so the caller gets confirmation without a second
        query. Must return a `LifecycleState` even when nothing was ever recorded (enabled=True,
        updated_by=None), not raise — matching `is_enabled`'s "no record = enabled" contract."""
        ...
