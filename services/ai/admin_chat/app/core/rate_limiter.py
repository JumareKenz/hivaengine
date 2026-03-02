"""
Redis sliding-window rate limiter for per-org request throttling.

Algorithm
─────────
Uses a Redis sorted-set with timestamp scores (ZADD / ZREMRANGEBYSCORE / ZCARD).
Each request inserts one member (uuid) with score = current Unix timestamp (ms).
Expired members outside the window are trimmed on every check, so the set stays
small and counts are always accurate.

Key format: hiva:rl:{org_id}:{action}
  e.g.       hiva:rl:org-uuid:chat
             hiva:rl:org-uuid:insights

Failure mode
────────────
If Redis is unavailable the check returns (True, limit, 60) — i.e. the request
is ALLOWED with a sentinel "degraded mode" response.  This avoids cascading
failures where a Redis outage blocks all org queries.

Usage
─────
    allowed, remaining, reset_after = await check_and_record(
        redis_client, org_id="org-uuid", action="chat", limit=60, window_seconds=3600
    )
    if not allowed:
        raise HTTPException(429, ...)
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Optional, Tuple

logger = logging.getLogger("hiva.rate_limiter")

# Redis key for caching org config (5-min TTL)
_ORG_CONFIG_CACHE_TTL = 300  # seconds
_ORG_CONFIG_KEY_PREFIX = "hiva:orgcfg:"


async def check_and_record(
    redis_client,                   # redis.asyncio.Redis  (or None / mock)
    org_id: str,
    action: str,
    limit: int,
    window_seconds: int = 3600,
) -> Tuple[bool, int, int]:
    """
    Sliding-window rate check + record in a single pipeline.

    Parameters
    ──────────
    redis_client    An initialised ``redis.asyncio.Redis`` instance, or None.
    org_id          Organisation identifier (used in key).
    action          Action label, e.g. ``"chat"`` or ``"insights"``.
    limit           Maximum allowed requests within *window_seconds*.
    window_seconds  Size of the sliding window in seconds (default 1 hour).

    Returns
    ───────
    (allowed, remaining, reset_after_seconds)
      allowed           True if the request should proceed.
      remaining         Remaining calls in the current window.
      reset_after       Seconds until the oldest call expires (≈ window end).
    """
    if redis_client is None:
        # Graceful degradation: allow all requests when Redis is down
        logger.warning(
            "Rate limiter: Redis unavailable — allowing %s:%s (degraded mode)",
            org_id, action,
        )
        return True, limit, window_seconds

    key = f"hiva:rl:{org_id}:{action}"
    now_ms = int(time.time() * 1000)
    window_start_ms = now_ms - window_seconds * 1000
    member = str(uuid.uuid4())

    try:
        pipe = redis_client.pipeline()
        # 1. Remove expired members outside the window
        pipe.zremrangebyscore(key, "-inf", window_start_ms)
        # 2. Count current members (after trimming)
        pipe.zcard(key)
        # 3. Get the oldest member's score to calculate reset_after
        pipe.zrange(key, 0, 0, withscores=True)
        results = await pipe.execute()

        current_count: int = results[1]
        oldest_entries = results[2]  # list of (member, score) or []

        allowed = current_count < limit

        if allowed:
            # 4. Record this request and set key TTL
            pipe2 = redis_client.pipeline()
            pipe2.zadd(key, {member: now_ms})
            pipe2.expire(key, window_seconds + 10)  # +10s buffer
            await pipe2.execute()
            remaining = limit - current_count - 1
        else:
            remaining = 0

        # Calculate when the oldest entry will leave the window
        if oldest_entries:
            oldest_ms = oldest_entries[0][1]
            reset_after = max(0, int((oldest_ms + window_seconds * 1000 - now_ms) / 1000))
        else:
            reset_after = window_seconds

        return allowed, max(remaining, 0), reset_after

    except Exception as exc:
        logger.warning(
            "Rate limiter error for %s:%s — allowing request: %s", org_id, action, exc
        )
        return True, limit, window_seconds


async def get_org_rate_limits(
    org_id: str,
    platform_pool,
    redis_client,
    default_chat: int = 60,
    default_insight: int = 20,
) -> Tuple[int, int]:
    """
    Return (chat_limit, insight_limit) for *org_id*.

    Lookup order:
      1. Redis cache (key: hiva:orgcfg:{org_id}, TTL 5 min)
      2. Platform DB orgs table
      3. Tier defaults: free→(30,10), standard→(60,20), enterprise→env config
      4. Global env defaults

    Returns (chat_limit, insight_limit).  Never raises.
    """
    # 1. Redis cache
    if redis_client is not None:
        try:
            cache_key = f"{_ORG_CONFIG_KEY_PREFIX}{org_id}"
            cached = await redis_client.get(cache_key)
            if cached:
                data = json.loads(cached)
                return int(data["chat"]), int(data["insight"])
        except Exception as exc:
            logger.debug("Org config cache miss for %s: %s", org_id, exc)

    # 2. Platform DB
    chat_limit = default_chat
    insight_limit = default_insight

    if platform_pool is not None:
        try:
            from app.repositories.org_connection_repo import OrgConnectionRepository
            repo = OrgConnectionRepository(platform_pool)
            org_row = await repo.get_org_config(org_id)
            if org_row:
                # Explicit per-org columns take priority
                if org_row.get("chat_rate_limit_per_hour"):
                    chat_limit = int(org_row["chat_rate_limit_per_hour"])
                elif org_row.get("tier"):
                    chat_limit, insight_limit = _tier_defaults(
                        org_row["tier"], default_chat, default_insight
                    )
                if org_row.get("insight_rate_limit_per_hour"):
                    insight_limit = int(org_row["insight_rate_limit_per_hour"])
        except Exception as exc:
            logger.debug("Org config DB lookup failed for %s: %s", org_id, exc)

    # 3. Cache result
    if redis_client is not None:
        try:
            cache_key = f"{_ORG_CONFIG_KEY_PREFIX}{org_id}"
            await redis_client.setex(
                cache_key,
                _ORG_CONFIG_CACHE_TTL,
                json.dumps({"chat": chat_limit, "insight": insight_limit}),
            )
        except Exception:
            pass

    return chat_limit, insight_limit


def _tier_defaults(tier: str, default_chat: int, default_insight: int) -> Tuple[int, int]:
    """Map tier name → (chat_limit, insight_limit)."""
    from app.core.config import settings

    tier_map = {
        "free":       (30, 10),
        "standard":   (default_chat, default_insight),
        "enterprise": (
            getattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT", 500),
            getattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT", 200),
        ),
    }
    return tier_map.get(tier.lower(), (default_chat, default_insight))


async def get_rate_limit_status(
    redis_client,
    org_id: str,
    action: str,
    limit: int,
    window_seconds: int = 3600,
) -> Tuple[int, int]:
    """
    Read-only count of current usage and remaining quota.
    Does NOT record a new request.

    Returns (used, remaining).
    """
    if redis_client is None:
        return 0, limit

    key = f"hiva:rl:{org_id}:{action}"
    now_ms = int(time.time() * 1000)
    window_start_ms = now_ms - window_seconds * 1000

    try:
        pipe = redis_client.pipeline()
        pipe.zremrangebyscore(key, "-inf", window_start_ms)
        pipe.zcard(key)
        results = await pipe.execute()
        used: int = results[1]
        return used, max(limit - used, 0)
    except Exception as exc:
        logger.warning("Rate limiter status error for %s:%s: %s", org_id, action, exc)
        return 0, limit
