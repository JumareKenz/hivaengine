"""
Structured JSON logging, correlated with the ambient tenant/trace context.

The point is not the JSON — Loki and Promtail are already running and would happily ingest plain
text. The point is that every line carries `correlation_id`, `tenant_id` and `trace_id` *without the
call site passing them*, so a single identifier from a user's response header pivots to the exact log
lines, audit rows, spans and events for that request. Log lines that cannot be joined to anything are
what makes an incident unreconstructable.

The filter is written to be incapable of breaking logging: it runs on every line including error
paths, so any failure inside it would amplify rather than report a problem. It uses the `current_*`
context accessors (which return None when unbound) rather than the `require_*` ones, and swallows
anything unexpected.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}

REDACT_KEYS = {"password", "secret", "token", "api_key", "apikey", "authorization", "credential", "bearer"}


class ContextFilter(logging.Filter):
    """Attaches ambient correlation/tenant/trace ids to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from shared.fabric.context import current_correlation_id, current_tenant_id

            record.correlation_id = current_correlation_id()
            record.tenant_id = current_tenant_id()
            record.trace_id, record.span_id = _current_span_ids()
        except Exception:  # noqa: BLE001 — a log filter must never raise; see module docstring.
            record.correlation_id = record.tenant_id = record.trace_id = record.span_id = None
        return True


def _current_span_ids() -> tuple[str | None, str | None]:
    """Reads the active OTel span if the SDK is installed and a span is recording.

    Returns (None, None) rather than raising when OTel is absent, so structured logging works on its
    own — a host that wants correlated logs should not be forced to adopt tracing first.
    """
    try:
        from opentelemetry import trace
    except ImportError:
        return None, None

    span = trace.get_current_span()
    context = span.get_span_context()
    if not context.is_valid:
        return None, None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: ("***redacted***" if any(m in str(k).lower() for m in REDACT_KEYS) else _redact(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    """One JSON object per line, which is what Promtail ships and Loki indexes.

    Extras passed via `logger.info(..., extra={...})` are included, so a capability can attach
    structured detail without inventing its own log format — passed through the same key-name
    redaction the audit path uses, because a log line is as permanent as an audit row in practice.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        for field in ("correlation_id", "tenant_id", "trace_id", "span_id"):
            value = getattr(record, field, None)
            if value:
                payload[field] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        extras = {k: v for k, v in record.__dict__.items() if k not in _RESERVED and not k.startswith("_")}
        for field in ("correlation_id", "tenant_id", "trace_id", "span_id"):
            extras.pop(field, None)
        if extras:
            payload["extra"] = _redact(extras)

        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Installs the formatter and context filter on the root handler.

    Replaces the root handler rather than adding one: uvicorn and FastAPI install their own, and
    adding another produces every line twice — which looks like duplicated work in a log search.
    """
    root = logging.getLogger()
    root.setLevel(level)

    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if json_output else logging.Formatter(
        "%(asctime)s %(levelname)s [%(correlation_id)s] %(name)s: %(message)s"
    ))
    handler.addFilter(ContextFilter())

    root.handlers = [handler]

    # uvicorn's access/error loggers default to propagate=False with their own handlers, so they
    # would otherwise bypass this entirely and emit unstructured, uncorrelated lines.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
