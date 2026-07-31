"""Correlated structured logging and real OpenTelemetry tracing.

Both are opt-in and degrade to no-ops, so a host adopts them independently and neither becomes a
hard dependency of the fabric core."""

from shared.fabric.observability.logging import ContextFilter, JsonFormatter, configure_logging
from shared.fabric.observability.tracing import configure_tracing, get_tracer, instrument_fastapi

__all__ = [
    "ContextFilter",
    "JsonFormatter",
    "configure_logging",
    "configure_tracing",
    "get_tracer",
    "instrument_fastapi",
]
