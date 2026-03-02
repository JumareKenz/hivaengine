"""Scheduled analytics tasks."""

import asyncio
import logging

from celery_app import celery

logger = logging.getLogger(__name__)


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@celery.task(name="app.tasks.analytics_tasks.compute_daily_analytics")
def compute_daily_analytics():
    """Compute and store daily analytics for all active chatbots."""
    from app.core.database import async_session
    from app.models.chatbot import Chatbot, ChatbotStatus
    from app.services.analytics_service import get_chatbot_summary
    from sqlalchemy import select

    async def _compute():
        async with async_session() as db:
            result = await db.execute(
                select(Chatbot).where(Chatbot.status == ChatbotStatus.ACTIVE)
            )
            chatbots = result.scalars().all()

            for chatbot in chatbots:
                try:
                    summary = await get_chatbot_summary(db, chatbot.id, days=1)
                    logger.info(
                        "Daily analytics for %s: %d conversations, %d messages",
                        chatbot.slug,
                        summary["total_conversations"],
                        summary["total_messages"],
                    )
                except Exception as e:
                    logger.error("Analytics failed for chatbot %s: %s", chatbot.id, e)

    _run_async(_compute())
