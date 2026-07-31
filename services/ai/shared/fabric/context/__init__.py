"""Tenant-aware ambient context: who the current task is acting for, and under which correlation id."""

from shared.fabric.context.asgi import CORRELATION_HEADER, CorrelationIdMiddleware, correlation_id_from_headers
from shared.fabric.context.scope import (
    ContextNotBound,
    bind_context,
    bind_correlation_id,
    current_context,
    current_correlation_id,
    current_tenant_id,
    require_context,
)

__all__ = [
    "CORRELATION_HEADER",
    "ContextNotBound",
    "CorrelationIdMiddleware",
    "bind_context",
    "bind_correlation_id",
    "correlation_id_from_headers",
    "current_context",
    "current_correlation_id",
    "current_tenant_id",
    "require_context",
]
