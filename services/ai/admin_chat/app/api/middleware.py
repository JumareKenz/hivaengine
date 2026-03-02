"""
Audit middleware for v2 API.
Adds request timing, audit logging, X-Query-ID headers, and security tracking.
"""
import time
import uuid
import logging
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from app.core.config import settings

logger = logging.getLogger("hiva.middleware")


class AuditMiddleware(BaseHTTPMiddleware):
    """Adds query ID tracking, request timing, and security audit to v2 endpoints"""

    async def dispatch(self, request: Request, call_next):
        # Only audit v2 endpoints
        if not request.url.path.startswith("/api/v2"):
            return await call_next(request)

        query_id = str(uuid.uuid4())
        request.state.query_id = query_id
        request.state.start_time = time.time()

        response: Response = await call_next(request)

        # Add tracking headers
        elapsed_ms = round((time.time() - request.state.start_time) * 1000, 2)
        response.headers["X-Query-ID"] = query_id
        response.headers["X-Execution-Time-Ms"] = str(elapsed_ms)

        audit_enabled = getattr(settings, "AUDIT_LOG_ENABLED", False)
        if audit_enabled:
            client_ip = "unknown"
            if request.client:
                client_ip = request.client.host
            logger.info(
                f"[AUDIT] {request.method} {request.url.path} "
                f"query_id={query_id} time={elapsed_ms}ms "
                f"status={response.status_code} ip={client_ip}"
            )

        # Track failed auth attempts for brute force detection
        if response.status_code == 401:
            try:
                from app.core.security_audit import security_audit, RequestContext
                client_ip = request.client.host if request.client else "unknown"
                is_burst = security_audit.track_failed_auth(client_ip)
                if is_burst:
                    logger.warning(
                        f"[SECURITY] Auth burst detected from {client_ip}"
                    )
            except Exception:
                pass

        return response
