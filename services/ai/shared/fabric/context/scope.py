"""
Ambient tenant/correlation scope for the current task.

`CapabilityContext` is passed explicitly into `execute()` — that stays the contract, and nothing
here replaces it. This module exists for the code that *cannot* take a context parameter: log
filters, OTel span enrichment, audit adapters buried three layers below the call site. Without it,
every one of those grows a `ctx` argument threaded through unrelated function signatures, and the
first place someone forgets to thread it is the place a log line loses its tenant.

Built on `contextvars`, which are per-task in asyncio: two concurrent requests for different tenants
get genuinely separate values, unlike a module-level global. `bind_context` restores the previous
value on exit via the ContextVar token rather than setting None, so nesting works and an inner scope
cannot erase an outer one.

Read paths deliberately have two flavours: `current_*` returns None when unset (correct for a log
filter, which must never raise), `require_*` raises (correct for an audit adapter, where a missing
tenant means something is wrong and writing the row anyway would produce misattributed evidence).
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from shared.fabric.contracts import CapabilityContext

_current_context: ContextVar[CapabilityContext | None] = ContextVar("hiva_capability_context", default=None)

_current_correlation_id: ContextVar[str | None] = ContextVar("hiva_correlation_id", default=None)
"""Tracked separately from the full context because it is known *earlier*. An ASGI middleware can
adopt an inbound correlation id before authentication has run, so there is a window where a
correlation id exists but no verified tenant does — collapsing the two would mean either logging
un-correlated lines during that window or inventing an unauthenticated context to hold the id."""


class ContextNotBound(RuntimeError):
    """Raised by the `require_*` accessors. A distinct type so a host can turn it into a 500 with a
    clear message rather than catching a bare RuntimeError from anywhere."""


@contextmanager
def bind_context(ctx: CapabilityContext) -> Iterator[CapabilityContext]:
    """Make `ctx` ambient for the duration of the block, restoring whatever was bound before.

    Also binds the correlation id, so the two can never disagree — a mismatch between the id in the
    logs and the id in the audit row is precisely the kind of drift that makes an incident
    unreconstructable.
    """
    context_token = _current_context.set(ctx)
    correlation_token = _current_correlation_id.set(ctx.correlation_id)
    try:
        yield ctx
    finally:
        _current_context.reset(context_token)
        _current_correlation_id.reset(correlation_token)


@contextmanager
def bind_correlation_id(correlation_id: str) -> Iterator[str]:
    """Bind only the correlation id — for the pre-authentication window described above."""
    token = _current_correlation_id.set(correlation_id)
    try:
        yield correlation_id
    finally:
        _current_correlation_id.reset(token)


def current_context() -> CapabilityContext | None:
    return _current_context.get()


def require_context() -> CapabilityContext:
    ctx = _current_context.get()
    if ctx is None:
        raise ContextNotBound(
            "No CapabilityContext is bound. Wrap the call in `with bind_context(ctx):` — the host "
            "does this once per invocation."
        )
    return ctx


def current_correlation_id() -> str | None:
    return _current_correlation_id.get()


def current_tenant_id() -> str | None:
    """Convenience for log filters and metric labels, which want the tenant and nothing else."""
    ctx = _current_context.get()
    return ctx.tenant_id if ctx else None
