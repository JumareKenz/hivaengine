"""Analytics service: metrics aggregation for chatbots."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, Message, MessageRole


async def get_chatbot_summary(
    db: AsyncSession,
    chatbot_id: uuid.UUID,
    days: int = 30,
) -> Dict:
    """Get summary analytics for a chatbot."""
    since = datetime.now(timezone.utc) - timedelta(days=days)

    # Total conversations
    conv_count = (await db.execute(
        select(func.count(Conversation.id))
        .where(Conversation.chatbot_id == chatbot_id, Conversation.created_at >= since)
    )).scalar() or 0

    # Total messages
    msg_count = (await db.execute(
        select(func.count(Message.id))
        .join(Conversation)
        .where(Conversation.chatbot_id == chatbot_id, Message.created_at >= since)
    )).scalar() or 0

    # Average satisfaction
    avg_rating = (await db.execute(
        select(func.avg(Conversation.satisfaction_rating))
        .where(
            Conversation.chatbot_id == chatbot_id,
            Conversation.satisfaction_rating.isnot(None),
            Conversation.created_at >= since,
        )
    )).scalar()

    # Average response time
    avg_retrieval = (await db.execute(
        select(func.avg(Message.retrieval_time_ms))
        .join(Conversation)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.ASSISTANT,
            Message.retrieval_time_ms.isnot(None),
            Message.created_at >= since,
        )
    )).scalar()

    avg_generation = (await db.execute(
        select(func.avg(Message.generation_time_ms))
        .join(Conversation)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.ASSISTANT,
            Message.generation_time_ms.isnot(None),
            Message.created_at >= since,
        )
    )).scalar()

    # Confidence distribution
    confidence_dist = {}
    for level in ["HIGH", "MEDIUM", "LOW", "NONE"]:
        count = (await db.execute(
            select(func.count(Message.id))
            .join(Conversation)
            .where(
                Conversation.chatbot_id == chatbot_id,
                Message.confidence_level == level,
                Message.created_at >= since,
            )
        )).scalar() or 0
        confidence_dist[level] = count

    return {
        "period_days": days,
        "total_conversations": conv_count,
        "total_messages": msg_count,
        "avg_satisfaction_rating": round(float(avg_rating), 2) if avg_rating else None,
        "avg_retrieval_time_ms": round(float(avg_retrieval), 1) if avg_retrieval else None,
        "avg_generation_time_ms": round(float(avg_generation), 1) if avg_generation else None,
        "confidence_distribution": confidence_dist,
    }


async def get_knowledge_gaps(
    db: AsyncSession,
    chatbot_id: uuid.UUID,
    days: int = 30,
    limit: int = 20,
) -> List[Dict]:
    """Find queries with low confidence — potential knowledge gaps."""
    since = datetime.now(timezone.utc) - timedelta(days=days)

    result = await db.execute(
        select(Message.content, Message.confidence_score, Message.confidence_level)
        .join(Conversation)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.USER,
            Message.created_at >= since,
        )
        .order_by(Message.confidence_score.asc().nulls_last())
        .limit(limit)
    )

    gaps = []
    for row in result:
        # Find the assistant response to this user message
        gaps.append({
            "query": row.content[:200],
            "confidence_score": row.confidence_score,
            "confidence_level": row.confidence_level,
        })

    return gaps


async def get_topic_clusters(
    db: AsyncSession,
    chatbot_id: uuid.UUID,
    days: int = 30,
) -> List[Dict]:
    """Simple keyword-based topic clustering from user messages."""
    since = datetime.now(timezone.utc) - timedelta(days=days)

    result = await db.execute(
        select(Message.content)
        .join(Conversation)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.USER,
            Message.created_at >= since,
        )
    )

    # Simple word frequency analysis
    from collections import Counter
    import re

    stopwords = {
        "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "do", "does", "did", "will", "would", "could",
        "should", "may", "might", "can", "i", "you", "he", "she", "it", "we",
        "they", "what", "which", "who", "when", "where", "why", "how", "this",
        "that", "these", "those", "and", "or", "but", "in", "on", "at", "to",
        "for", "of", "with", "by", "from", "not", "no", "my", "your", "me",
    }

    word_counts = Counter()
    for row in result:
        words = re.findall(r"\b[a-z]{3,}\b", row.content.lower())
        for w in words:
            if w not in stopwords:
                word_counts[w] += 1

    return [
        {"topic": word, "count": count}
        for word, count in word_counts.most_common(20)
    ]
