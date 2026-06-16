"""IP allowlist middleware — configurable via ALLOWED_IPS env var."""

import ipaddress
import logging
from typing import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import settings

logger = logging.getLogger(__name__)

_ALLOWED_NETWORKS: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []


def _parse_allowed_ips() -> None:
    raw = settings.ALLOWED_IPS.strip()
    if not raw:
        return
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            if "/" in entry:
                _ALLOWED_NETWORKS.append(ipaddress.ip_network(entry, strict=False))
            else:
                _ALLOWED_NETWORKS.append(ipaddress.ip_network(f"{entry}/32", strict=False))
        except ValueError:
            logger.warning("Invalid IP/CIDR in ALLOWED_IPS: %s", entry)


_parse_allowed_ips()


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("X-Real-IP")
    if real_ip:
        return real_ip.strip()
    return request.client.host if request.client else "unknown"


class IPAllowlistMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if not _ALLOWED_NETWORKS:
            return await call_next(request)

        client_ip = _get_client_ip(request)
        try:
            addr = ipaddress.ip_address(client_ip)
        except ValueError:
            logger.warning("Unparseable client IP: %s", client_ip)
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})

        if not any(addr in net for net in _ALLOWED_NETWORKS):
            logger.warning("Blocked request from %s (not in allowlist)", client_ip)
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})

        return await call_next(request)
