"""Token bucket rate limiter middleware."""

import time
from collections import defaultdict
from typing import Dict, Tuple

from fastapi import Request, HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import settings


class TokenBucket:
    """Simple in-memory token bucket."""

    def __init__(self, rate: float, burst: int):
        self.rate = rate  # tokens per second
        self.burst = burst
        self._buckets: Dict[str, Tuple[float, float]] = {}  # key -> (tokens, last_time)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        tokens, last_time = self._buckets.get(key, (self.burst, now))

        # Add tokens based on elapsed time
        elapsed = now - last_time
        tokens = min(self.burst, tokens + elapsed * self.rate)

        if tokens >= 1:
            self._buckets[key] = (tokens - 1, now)
            return True

        self._buckets[key] = (tokens, now)
        return False


_bucket = TokenBucket(
    rate=settings.RATE_LIMIT_REQUESTS_PER_MINUTE / 60.0,
    burst=settings.RATE_LIMIT_BURST,
)


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Rate limit by API key or IP
        key = request.headers.get("X-API-Key") or request.client.host if request.client else "unknown"

        if not _bucket.allow(key):
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please try again later."},
            )

        return await call_next(request)
