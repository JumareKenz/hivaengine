"""
Event emitter — notifies Port 8001 when an org DB connection is created,
updated, or revoked so Port 8001 can evict stale pools and register new ones.

Reliability design
──────────────────
  1. Try immediate HTTP POST to Port 8001's internal notify endpoint.
  2. On success (HTTP 2xx) → done.
  3. On failure (network error, 5xx, timeout) → push event to Redis list
     hiva:events:conn_notify:{org_id} with 24-hour TTL.
  4. Background retry task polls every EVENT_RETRY_INTERVAL_SECONDS.
  5. After EVENT_MAX_RETRIES failures → write to connection_events DB table
     for manual inspection (non-blocking).

Port 8001's /internal/connections/notify endpoint is out of scope here.
We only build the emission side.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("hiva.platform.event_emitter")

# Redis key template: list of JSON-serialised event dicts
_QUEUE_KEY = "hiva:events:conn_notify:{org_id}"
_QUEUE_TTL = 86_400  # 24 hours in seconds

# Singleton Redis client for event queue (DB 4)
_event_redis = None


def init_event_redis(redis_url: str, db: int = 4):
    """Initialise the event emitter Redis client. Call once at startup."""
    global _event_redis
    import redis.asyncio as aioredis
    base = redis_url.rsplit("/", 1)[0]
    _event_redis = aioredis.from_url(f"{base}/{db}", decode_responses=True)
    logger.info("Event emitter Redis client initialised (DB %d)", db)
    return _event_redis


async def close_event_redis():
    global _event_redis
    if _event_redis is not None:
        await _event_redis.aclose()
        _event_redis = None


def _get_redis():
    return _event_redis


# ── Core emit function ────────────────────────────────────────────────────────

async def emit_connection_event(
    *,
    org_id: str,
    connection_id: str,
    action: str,       # created | updated | revoked | status_changed
    db_type: str,
    new_status: Optional[str] = None,
    admin_chat_url: str = "http://localhost:8001",
    max_retries: int = 3,
) -> None:
    """
    Fire the connection event to Port 8001.  Non-blocking — queues on failure.
    Never raises; failures are logged and queued.
    """
    event: Dict[str, Any] = {
        "org_id": org_id,
        "connection_id": connection_id,
        "action": action,
        "db_type": db_type,
        "new_status": new_status,
        "emitted_at": time.time(),
        "retry_count": 0,
    }

    success = await _try_emit(event, admin_chat_url)
    if not success:
        await _queue_event(event, org_id)


async def _try_emit(event: Dict[str, Any], admin_chat_url: str) -> bool:
    """
    POST the event to Port 8001's internal notify endpoint.
    Returns True on HTTP 2xx, False on any failure.
    Never raises.
    """
    try:
        import httpx
        from app.core.config import settings as _settings
        payload = {k: v for k, v in event.items() if k not in ("emitted_at", "retry_count")}
        headers = {}
        if _settings.INTERNAL_BRIDGE_SECRET:
            headers["X-Internal-Secret"] = _settings.INTERNAL_BRIDGE_SECRET
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{admin_chat_url}/internal/connections/sync",
                json=payload,
                headers=headers,
            )
        if resp.status_code < 300:
            logger.debug(
                "Connection event emitted: action=%s conn=%s",
                event.get("action"), event.get("connection_id"),
            )
            return True
        logger.warning(
            "Port 8001 returned %d for connection event (conn=%s) — queuing for retry",
            resp.status_code, event.get("connection_id"),
        )
        return False
    except Exception as exc:
        logger.warning(
            "Could not reach Port 8001 for connection event (conn=%s): %s — queuing",
            event.get("connection_id"), type(exc).__name__,
        )
        return False


async def _queue_event(event: Dict[str, Any], org_id: str) -> None:
    """Push the event to the Redis retry queue."""
    redis = _get_redis()
    if redis is None:
        logger.warning(
            "Event Redis unavailable — connection event lost (conn=%s)",
            event.get("connection_id"),
        )
        return
    try:
        key = _QUEUE_KEY.format(org_id=org_id)
        await redis.rpush(key, json.dumps(event))
        await redis.expire(key, _QUEUE_TTL)
        logger.info("Connection event queued for retry: key=%s", key)
    except Exception as exc:
        logger.error(
            "Failed to queue connection event (conn=%s): %s",
            event.get("connection_id"), exc,
        )


# ── Background retry task ─────────────────────────────────────────────────────

async def run_event_retry_loop(
    admin_chat_url: str = "http://localhost:8001",
    interval_seconds: int = 30,
    max_retries: int = 3,
) -> None:
    """
    Background coroutine: scans all org event queues and retries pending events.
    Should be started as an asyncio.Task during app lifespan.
    """
    logger.info(
        "Event retry loop started (interval=%ds, max_retries=%d)",
        interval_seconds, max_retries,
    )
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await _process_retry_queues(admin_chat_url, max_retries)
        except asyncio.CancelledError:
            logger.info("Event retry loop cancelled — shutting down")
            break
        except Exception as exc:
            logger.error("Event retry loop unexpected error: %s", exc)


async def _process_retry_queues(admin_chat_url: str, max_retries: int) -> None:
    redis = _get_redis()
    if redis is None:
        return

    try:
        # Find all event queue keys
        pattern = _QUEUE_KEY.format(org_id="*")
        keys = await redis.keys(pattern)
    except Exception as exc:
        logger.warning("Could not scan event queue keys: %s", exc)
        return

    for key in keys:
        await _drain_queue(key, redis, admin_chat_url, max_retries)


async def _drain_queue(
    key: str,
    redis,
    admin_chat_url: str,
    max_retries: int,
) -> None:
    """Process all events in a single queue key."""
    try:
        # Read all items without removing (we'll remove on success)
        items = await redis.lrange(key, 0, -1)
    except Exception:
        return

    for i, item_str in enumerate(items):
        try:
            event = json.loads(item_str)
        except json.JSONDecodeError:
            # Corrupt entry — remove it
            await redis.lrem(key, 1, item_str)
            continue

        retry_count = event.get("retry_count", 0)

        if retry_count >= max_retries:
            # Dead-letter: log prominently and remove from queue
            logger.error(
                "Connection event exceeded max retries (%d) — giving up: "
                "action=%s conn=%s org=%s",
                max_retries,
                event.get("action"),
                event.get("connection_id"),
                event.get("org_id"),
            )
            await redis.lrem(key, 1, item_str)
            continue

        success = await _try_emit(event, admin_chat_url)
        if success:
            await redis.lrem(key, 1, item_str)
        else:
            # Increment retry count — update the entry in place
            event["retry_count"] = retry_count + 1
            await redis.lrem(key, 1, item_str)
            await redis.rpush(key, json.dumps(event))
            await redis.expire(key, _QUEUE_TTL)
