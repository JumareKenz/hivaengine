"""Per-IP rate limiter for the public ask gateway.

Redis-backed sliding window using fixed-bucket counters keyed by minute and day.
Fails open: if Redis is unavailable the request is allowed and a warning is logged,
so an infrastructure outage never manifests as a user-visible 429.
"""

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Optional

import redis.asyncio as aioredis

from app.core.config import settings

logger = logging.getLogger(__name__)

_client: Optional[aioredis.Redis] = None


def init_public_redis() -> aioredis.Redis:
    global _client
    base = settings.REDIS_URL.rsplit("/", 1)[0]
    _client = aioredis.from_url(
        f"{base}/{settings.PUBLIC_ASK_REDIS_DB}",
        decode_responses=True,
    )
    logger.info(
        "Public-ask Redis client initialised (DB %d)", settings.PUBLIC_ASK_REDIS_DB,
    )
    return _client


def get_public_redis() -> Optional[aioredis.Redis]:
    return _client


async def close_public_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def hash_ip(ip: str) -> str:
    """Short stable hash used for log correlation + rate-limit keys."""
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]


@dataclass
class RateLimitDecision:
    allowed: bool
    reason: Optional[str] = None           # "per_minute" | "per_day" | None
    minute_count: int = 0
    day_count: int = 0


async def check_and_increment(ip: str) -> RateLimitDecision:
    """
    Increment counters and return whether the request is allowed.

    Keys:
      hiva:pub:rl:min:{ip_hash}:{YYYYMMDDHHMM}   TTL 120s
      hiva:pub:rl:day:{ip_hash}:{YYYYMMDD}       TTL 90000s (25h)
    """
    r = _client
    if r is None:
        logger.warning("public_ask_rate_limit redis_unavailable — failing open")
        return RateLimitDecision(allowed=True, reason=None)

    now = time.gmtime()
    minute_bucket = time.strftime("%Y%m%d%H%M", now)
    day_bucket = time.strftime("%Y%m%d", now)
    ip_h = hash_ip(ip)

    min_key = f"hiva:pub:rl:min:{ip_h}:{minute_bucket}"
    day_key = f"hiva:pub:rl:day:{ip_h}:{day_bucket}"

    try:
        pipe = r.pipeline(transaction=False)
        pipe.incr(min_key, 1)
        pipe.expire(min_key, 120)
        pipe.incr(day_key, 1)
        pipe.expire(day_key, 90000)
        min_count, _, day_count, _ = await pipe.execute()
    except Exception as exc:
        logger.warning("public_ask_rate_limit redis_error=%s — failing open", exc)
        return RateLimitDecision(allowed=True, reason=None)

    min_count = int(min_count)
    day_count = int(day_count)

    if day_count > settings.PUBLIC_ASK_RATE_PER_DAY:
        return RateLimitDecision(
            allowed=False, reason="per_day",
            minute_count=min_count, day_count=day_count,
        )
    if min_count > settings.PUBLIC_ASK_RATE_PER_MIN:
        return RateLimitDecision(
            allowed=False, reason="per_minute",
            minute_count=min_count, day_count=day_count,
        )
    return RateLimitDecision(
        allowed=True, minute_count=min_count, day_count=day_count,
    )
