"""
Simple in-memory token-bucket rate limiting, reusable across HIVA's HTTP services.

RC1 review (docs/platform/RC1-REVIEW.md §1, finding #2 — blocker) found orchestrator's capability
invoke route (`POST /api/v2/capabilities/{name}/invoke` — the one route that can trigger real LLM
calls, real cross-service HTTP, real PHI processing) had zero rate limiting, unlike
chatbot_platform's own routes (`app/middleware/rate_limiter.py`) or admin_chat's
(`app/core/rate_limiter.py`). This is a new shared module for any service that needs the same
simple per-key limiting from here on, not a replacement for those — neither is broken, and
refactoring working, unrelated code isn't this fix's job.

In-memory only: correct for a single-process deployment, and an honest approximation (not a hard
guarantee) once a service runs multiple workers/replicas, since each process keeps its own
buckets. A cross-process limit needs a shared store (Redis, the same one chatbot_platform's
`public_rate_limiter.py` already uses for its own anonymous-traffic limiting) — out of scope
here; documented so the limitation is explicit, not silently assumed away.
"""

import time
from collections import OrderedDict


class TokenBucket:
    """Tokens refill continuously at `rate` per second, up to `burst`. `allow()` both checks and
    consumes in one call, so a caller can't race a separate check-then-consume step. Correct for
    asyncio's single-threaded event loop (same assumption chatbot_platform's own TokenBucket
    already makes), not for real OS-thread concurrency.

    Bounded by `max_keys` (LRU eviction of the least-recently-touched key) — chatbot_platform's
    original version has no such bound and grows unboundedly with the number of distinct keys
    (IPs/API keys) seen over a long-running process's lifetime; fixed here since this is new code.
    """

    def __init__(self, rate: float, burst: int, *, max_keys: int = 10_000) -> None:
        self.rate = rate
        self.burst = burst
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        tokens, last_time = self._buckets.pop(key, (float(self.burst), now))

        elapsed = now - last_time
        tokens = min(float(self.burst), tokens + elapsed * self.rate)

        allowed = tokens >= 1
        if allowed:
            tokens -= 1

        self._buckets[key] = (tokens, now)
        self._buckets.move_to_end(key)
        if len(self._buckets) > self._max_keys:
            self._buckets.popitem(last=False)

        return allowed


class RateLimitExceeded(Exception):
    """Raised by `RateLimiter.check()`. Kept as a plain exception rather than an HTTPException so
    this module has no FastAPI dependency for its core logic — the caller (a route or dependency)
    decides how to turn this into an HTTP response."""

    def __init__(self, key: str) -> None:
        super().__init__(f"Rate limit exceeded for {key!r}")
        self.key = key


class RateLimiter:
    """A named token bucket keyed by whatever the caller considers the right quota boundary —
    tenant id, user id, API key, IP, or a composite. The right key depends on the route; this
    class doesn't guess one."""

    def __init__(self, *, requests_per_minute: float, burst: int) -> None:
        self._bucket = TokenBucket(rate=requests_per_minute / 60.0, burst=burst)

    def check(self, key: str) -> None:
        if not self._bucket.allow(key):
            raise RateLimitExceeded(key)
