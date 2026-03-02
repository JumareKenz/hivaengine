"""Scheduled cleanup tasks."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from celery_app import celery

logger = logging.getLogger(__name__)


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@celery.task(name="app.tasks.cleanup_tasks.purge_expired_data")
def purge_expired_data():
    """Purge expired API keys and old archived chatbot data."""
    from app.core.database import async_session
    from app.models.organization import ApiKey
    from sqlalchemy import delete

    async def _purge():
        async with async_session() as db:
            now = datetime.now(timezone.utc)

            # Deactivate expired API keys
            result = await db.execute(
                delete(ApiKey).where(
                    ApiKey.expires_at.isnot(None),
                    ApiKey.expires_at < now,
                    ApiKey.is_active.is_(True),
                )
            )
            if result.rowcount:
                logger.info("Deactivated %d expired API keys", result.rowcount)

            await db.commit()

    _run_async(_purge())
