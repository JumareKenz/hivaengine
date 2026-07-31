"""
Uniform error-response envelope for HIVA's HTTP services.

RC1 review (docs/platform/RC1-REVIEW.md §1, finding #1 — blocker) found 226 raw `HTTPException`
call sites across admin_chat and chatbot_platform, each replying with whatever ad hoc `detail`
shape its author happened to write, while orchestrator's capability API already has a typed,
consistent one: `HTTPException(status_code=exc.status_code, detail={"code", "message", "details"})`
(`orchestrator/app/api/v2/capabilities.py::_http_error`, itself projecting
`shared/fabric/contracts/errors.py::ErrorInfo`).

Rewriting 226 call sites — several inside files that carry pre-existing uncommitted in-flight
work — was rejected as the fix: too large a diff, and it would touch files this platform's own
working rules say not to touch without a narrow, explicit exception. Instead, this module
registers one global FastAPI exception handler per app that normalizes *every* response through
the same `{"code", "message", "details"}` shape, without changing what any existing route raises.
A route that already raises `HTTPException(detail={"code": ..., ...})` (the pattern orchestrator's
capability API uses) passes through unchanged; a route that raises `HTTPException(detail="a
string")` (every pre-existing site in admin_chat/chatbot_platform) gets that string wrapped with a
`code` derived from the HTTP status. Both end up identical on the wire.
"""

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("hiva.middleware.errors")

STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "invalid_input",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "unavailable",
    504: "timeout",
}
"""Mirrors the `code` vocabulary `shared/fabric/contracts/errors.py`'s `CapabilityError`
subclasses already use for the codes that overlap (`invalid_input`, `permission_denied`'s sibling
`forbidden`, etc.) — deliberately not importing that module here, since these two services aren't
part of the capability fabric and shouldn't take a dependency on it just for an error-code
vocabulary; the overlap is a convention, not a shared import."""


def _envelope(status_code: int, detail: Any) -> dict[str, Any]:
    """A `detail` that's already the typed shape (a dict carrying its own `code`) passes through
    unchanged — this is what lets a route opt into richer error codes without this module knowing
    about it. Anything else (the common case: a plain string) gets wrapped with a code derived
    from the HTTP status, so every response ends up in one shape either way."""
    if isinstance(detail, dict) and "code" in detail:
        return detail
    return {
        "code": STATUS_CODES.get(status_code, "http_error"),
        "message": str(detail),
        "details": {},
    }


def register_error_handlers(app: FastAPI) -> None:
    """Call once, right after `app = FastAPI(...)`."""

    @app.exception_handler(HTTPException)
    async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": _envelope(exc.status_code, exc.detail)},
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """A safety net for genuinely unhandled exceptions (bugs), not a substitute for a route
        raising a meaningful `HTTPException`. Logs the real exception server-side; never leaks it
        into the response — a stack trace in an API response is its own, separate security gap."""
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "code": "internal_error",
                    "message": "An unexpected error occurred.",
                    "details": {},
                }
            },
        )
