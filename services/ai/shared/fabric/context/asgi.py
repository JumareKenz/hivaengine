"""
Correlation-id propagation as pure ASGI middleware.

Deliberately written against the raw ASGI protocol (a callable taking `scope, receive, send`) rather
than Starlette's `BaseHTTPMiddleware`, so the fabric core keeps its no-web-framework property from
`shared/fabric/__init__.py`. It mounts on any ASGI app — FastAPI, Starlette, or anything else a
future capability host is written in — via `app.add_middleware(CorrelationIdMiddleware)`.

What it deliberately does NOT do: bind a tenant. Tenancy comes from a *verified* credential, and
verification happens in the host's auth dependency (the orchestrator's `get_current_user`, RS256, no
header-trust bypass). A middleware that read a tenant from a header would be trusting the client for
the single most security-relevant field in the system. So this binds the correlation id only, and
the host binds the full context once authentication has actually run.
"""

import uuid

CORRELATION_HEADER = b"x-correlation-id"
REQUEST_ID_HEADER = b"x-request-id"
TRACEPARENT_HEADER = b"traceparent"

_MAX_CORRELATION_ID_LENGTH = 200


def _extract_trace_id(traceparent: str) -> str | None:
    """W3C traceparent is `version-traceid-spanid-flags`; the trace id is the part that identifies
    the whole distributed operation. Parsed leniently — a malformed header from an upstream should
    cost us a correlation id, not a request."""
    parts = traceparent.split("-")
    if len(parts) >= 3 and len(parts[1]) == 32 and parts[1].strip("0"):
        return parts[1]
    return None


def correlation_id_from_headers(headers: list[tuple[bytes, bytes]]) -> str | None:
    """Honours, in order: an explicit correlation id, a W3C traceparent (so HIVA joins a trace that
    started upstream rather than starting a second, disconnected one), then a request id."""
    lookup = {name.lower(): value for name, value in headers}

    for header in (CORRELATION_HEADER, REQUEST_ID_HEADER):
        raw = lookup.get(header)
        if raw:
            return raw.decode("latin-1")[:_MAX_CORRELATION_ID_LENGTH]

    traceparent = lookup.get(TRACEPARENT_HEADER)
    if traceparent:
        return _extract_trace_id(traceparent.decode("latin-1"))

    return None


class CorrelationIdMiddleware:
    """Binds a correlation id for the lifetime of each request and echoes it back on the response.

    Echoing matters: a caller reporting a problem can quote the id from their own response headers,
    and it will match the audit rows, log lines, spans, and emitted events for that request.
    """

    def __init__(self, app, header_name: bytes = CORRELATION_HEADER) -> None:
        self.app = app
        self.header_name = header_name

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        # Imported here rather than at module scope so this file stays importable (and testable)
        # without the rest of the context package being initialised first.
        from shared.fabric.context.scope import bind_correlation_id

        correlation_id = correlation_id_from_headers(scope.get("headers") or []) or str(uuid.uuid4())

        async def send_with_correlation_id(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((self.header_name, correlation_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        with bind_correlation_id(correlation_id):
            await self.app(scope, receive, send_with_correlation_id)
