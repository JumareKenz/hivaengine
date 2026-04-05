"""
Agent session Redis client.
Uses DB 3 (DB 0 = general, DB 1 = Celery broker, DB 2 = Celery results, DB 5 = voice).
Initialised once at application startup via init_agent_redis().
"""

import logging
from typing import Optional

import redis.asyncio as aioredis

from app.core.config import settings

logger = logging.getLogger(__name__)

_client: Optional[aioredis.Redis] = None


def init_agent_redis() -> aioredis.Redis:
    global _client
    base = settings.REDIS_URL.rsplit("/", 1)[0]
    _client = aioredis.from_url(f"{base}/3", decode_responses=True)
    logger.info("Agent Redis client initialised (DB 3)")
    return _client


def get_agent_redis() -> Optional[aioredis.Redis]:
    return _client


async def close_agent_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
        logger.info("Agent Redis client closed")
