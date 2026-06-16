"""
Request audit logging middleware — structured JSON output.

Emits one log line per request with:
  correlation_id, method, path, status, latency_ms, client_ip
"""

import logging
import time
import uuid

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("hiva.audit")

_QUIET_PATHS = {"/metrics", "/health", "/api/v1/health", "/api/public/ask/health"}


class RequestLoggerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        request.state.correlation_id = correlation_id

        start = time.time()
        response = await call_next(request)
        latency_ms = round((time.time() - start) * 1000, 1)

        level = logging.DEBUG if request.url.path in _QUIET_PATHS else logging.INFO
        logger.log(
            level,
            "http_request",
            extra={
                "correlation_id": correlation_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "latency_ms": latency_ms,
                "client": request.client.host if request.client else "unknown",
            },
        )

        response.headers["X-Correlation-ID"] = correlation_id
        return response
