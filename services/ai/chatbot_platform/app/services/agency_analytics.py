"""
Org-wide analytics service for the agency dashboard.

All queries are scoped to a single organisation's chatbots and use
agency Bearer token auth (not org-admin key auth).
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chatbot import Chatbot
from app.models.conversation import Conversation, Message, MessageRole

# ---------------------------------------------------------------------------
# Period helpers
# ---------------------------------------------------------------------------

_PERIOD_DAYS: Dict[str, int] = {
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "1y": 365,
}
VALID_PERIODS = list(_PERIOD_DAYS.keys())


def parse_period(period: str) -> int:
    """Convert a period string to an integer number of days.

    Raises ValueError for unrecognised values so callers can return 400.
    """
    try:
        return _PERIOD_DAYS[period]
    except KeyError:
        raise ValueError(f"Invalid period '{period}'. Must be one of: {VALID_PERIODS}")


def _window(period_days: int) -> Tuple[datetime, datetime]:
    """Return (start, end) for the current window."""
    now = datetime.now(timezone.utc)
    return now - timedelta(days=period_days), now


def _prev_window(period_days: int) -> Tuple[datetime, datetime]:
    """Return (start, end) for the previous equal-length window."""
    now = datetime.now(timezone.utc)
    end = now - timedelta(days=period_days)
    start = end - timedelta(days=period_days)
    return start, end


# ---------------------------------------------------------------------------
# Keyword classifiers
# ---------------------------------------------------------------------------

_CATEGORY_PATTERNS: List[Tuple[str, List[str]]] = [
    ("Enrollment", ["enroll", "register", "sign up", "join", "apply", "registration", "application"]),
    ("Benefits", ["benefit", "coverage", "covered", "eligible", "entitle", "what is covered"]),
    ("Provider", ["provider", "doctor", "hospital", "clinic", "facility", "phcp", "find a"]),
    ("Claims", ["claim", "reimburse", "reimburs", "payment", "bill", "invoice", "refund", "fee"]),
    ("Policy", ["policy", "rule", "scheme", "programme", "program", "act", "law", "guideline"]),
    ("Services", ["service", "available", "offer", "what can", "how do"]),
    ("Technical", ["error", "problem", "issue", "not working", "cannot", "can't", "failed"]),
]
_DEFAULT_CATEGORY = "General Inquiry"

_INTENT_PATTERNS: List[Tuple[str, List[str]]] = [
    ("Enrollment Inquiry", ["enroll", "register", "sign up", "join", "apply", "registration"]),
    ("Benefits & Coverage", ["benefit", "coverage", "covered", "eligible", "entitle", "included"]),
    ("Provider Lookup", ["provider", "doctor", "hospital", "clinic", "facility", "phcp", "near me", "find a"]),
    ("Claims & Billing", ["claim", "reimburse", "reimburs", "payment", "bill", "invoice", "refund", "cost", "fee"]),
    ("Policy Information", ["policy", "rule", "scheme", "programme", "program", "act", "law", "guideline", "regulation"]),
    ("Eligibility Check", ["am i eligible", "qualify", "qualified", "can i get", "who can", "requirement", "criteria"]),
    ("Technical Support", ["error", "problem", "issue", "not working", "cannot", "can't", "fail"]),
]
_DEFAULT_INTENT = "General Inquiry"


def _classify(text: str, patterns: List[Tuple[str, List[str]]], default: str) -> str:
    low = text.lower()
    for label, keywords in patterns:
        if any(kw in low for kw in keywords):
            return label
    return default


# ---------------------------------------------------------------------------
# Internal helper: chatbot IDs for org
# ---------------------------------------------------------------------------

async def _chatbot_ids(db: AsyncSession, org_id: uuid.UUID) -> List[uuid.UUID]:
    rows = (await db.execute(
        select(Chatbot.id).where(Chatbot.organization_id == org_id)
    )).scalars().all()
    return list(rows)


# ---------------------------------------------------------------------------
# 1. Summary
# ---------------------------------------------------------------------------

async def get_org_summary(
    db: AsyncSession,
    org_id: uuid.UUID,
    period_days: int,
) -> Dict[str, Any]:
    """Return org-wide summary KPIs + period-over-period changes."""

    cids = await _chatbot_ids(db, org_id)
    if not cids:
        return _empty_summary()

    cur_start, cur_end = _window(period_days)
    prv_start, prv_end = _prev_window(period_days)

    async def _conv_count(start: datetime, end: datetime) -> int:
        return (await db.execute(
            select(func.count(Conversation.id)).where(
                Conversation.chatbot_id.in_(cids),
                Conversation.created_at >= start,
                Conversation.created_at < end,
            )
        )).scalar() or 0

    async def _query_count(start: datetime, end: datetime) -> int:
        return (await db.execute(
            select(func.count(Message.id))
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.chatbot_id.in_(cids),
                Message.role == MessageRole.USER,
                Message.created_at >= start,
                Message.created_at < end,
            )
        )).scalar() or 0

    async def _avg_response_ms(start: datetime, end: datetime) -> float | None:
        val = (await db.execute(
            select(func.avg(
                func.coalesce(Message.retrieval_time_ms, 0) +
                func.coalesce(Message.generation_time_ms, 0)
            ))
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.chatbot_id.in_(cids),
                Message.role == MessageRole.ASSISTANT,
                Message.created_at >= start,
                Message.created_at < end,
            )
        )).scalar()
        return float(val) if val is not None else None

    async def _satisfaction_rate(start: datetime, end: datetime) -> float | None:
        avg = (await db.execute(
            select(func.avg(Conversation.satisfaction_rating))
            .where(
                Conversation.chatbot_id.in_(cids),
                Conversation.satisfaction_rating.isnot(None),
                Conversation.created_at >= start,
                Conversation.created_at < end,
            )
        )).scalar()
        # satisfaction_rating is 1-5; express as percentage out of 5
        return round(float(avg) / 5.0 * 100, 1) if avg is not None else None

    # Fetch current + previous window in parallel-ish (sequential awaits, light queries)
    cur_conv = await _conv_count(cur_start, cur_end)
    prv_conv = await _conv_count(prv_start, prv_end)

    cur_qry = await _query_count(cur_start, cur_end)
    prv_qry = await _query_count(prv_start, prv_end)

    cur_rt = await _avg_response_ms(cur_start, cur_end)
    prv_rt = await _avg_response_ms(prv_start, prv_end)

    cur_sat = await _satisfaction_rate(cur_start, cur_end)
    prv_sat = await _satisfaction_rate(prv_start, prv_end)

    def _pct_change(curr: float, prev: float) -> float:
        if not prev:
            return 0.0
        return round((curr - prev) / prev * 100, 1)

    return {
        "total_conversations": cur_conv,
        "total_queries": cur_qry,
        "avg_response_time_ms": round(cur_rt) if cur_rt is not None else 0,
        "satisfaction_rate": cur_sat if cur_sat is not None else 0.0,
        # Period-over-period deltas
        "change_conversations_pct": _pct_change(cur_conv, prv_conv),
        "change_queries_pct": _pct_change(cur_qry, prv_qry),
        "change_response_time_ms": (
            round(cur_rt - prv_rt) if (cur_rt is not None and prv_rt is not None) else 0
        ),
        "change_satisfaction_pct": (
            round(cur_sat - prv_sat, 1) if (cur_sat is not None and prv_sat is not None) else 0.0
        ),
    }


def _empty_summary() -> Dict[str, Any]:
    return {
        "total_conversations": 0,
        "total_queries": 0,
        "avg_response_time_ms": 0,
        "satisfaction_rate": 0.0,
        "change_conversations_pct": 0.0,
        "change_queries_pct": 0.0,
        "change_response_time_ms": 0,
        "change_satisfaction_pct": 0.0,
    }


# ---------------------------------------------------------------------------
# 2. Top queries
# ---------------------------------------------------------------------------

async def get_top_queries(
    db: AsyncSession,
    org_id: uuid.UUID,
    period_days: int,
    limit: int,
) -> List[Dict[str, Any]]:
    """Return the most frequent user queries with category classification."""

    cids = await _chatbot_ids(db, org_id)
    if not cids:
        return []

    since, _ = _window(period_days)

    # Group by normalised content at the DB level to avoid pulling all rows
    rows = (await db.execute(
        select(
            func.lower(func.trim(Message.content)).label("query"),
            func.count(Message.id).label("count"),
        )
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Conversation.chatbot_id.in_(cids),
            Message.role == MessageRole.USER,
            Message.created_at >= since,
            func.length(Message.content) > 3,   # skip empty/noise
        )
        .group_by(func.lower(func.trim(Message.content)))
        .order_by(func.count(Message.id).desc())
        .limit(limit)
    )).all()

    return [
        {
            "query": row.query,
            "count": row.count,
            "category": _classify(row.query, _CATEGORY_PATTERNS, _DEFAULT_CATEGORY),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# 3. Intent distribution
# ---------------------------------------------------------------------------

async def get_intent_distribution(
    db: AsyncSession,
    org_id: uuid.UUID,
    period_days: int,
) -> List[Dict[str, Any]]:
    """Classify user messages into intent buckets and return distribution."""

    cids = await _chatbot_ids(db, org_id)
    if not cids:
        return []

    since, _ = _window(period_days)

    # Fetch up to 20 000 recent user messages; ample for aggregate intent stats
    rows = (await db.execute(
        select(Message.content)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Conversation.chatbot_id.in_(cids),
            Message.role == MessageRole.USER,
            Message.created_at >= since,
            func.length(Message.content) > 3,
        )
        .limit(20_000)
    )).scalars().all()

    counts: Counter = Counter()
    for content in rows:
        intent = _classify(content, _INTENT_PATTERNS, _DEFAULT_INTENT)
        counts[intent] += 1

    total = sum(counts.values()) or 1  # avoid division by zero

    # Return all defined intents even if count is 0, then General Inquiry
    all_intents = [label for label, _ in _INTENT_PATTERNS] + [_DEFAULT_INTENT]
    seen: set = set()
    result = []
    for intent in all_intents:
        if intent in seen:
            continue
        seen.add(intent)
        c = counts.get(intent, 0)
        result.append({
            "intent": intent,
            "count": c,
            "percent": round(c / total * 100, 1),
        })

    # Sort by count desc, drop zero-count intents with no data
    result.sort(key=lambda x: x["count"], reverse=True)
    return [r for r in result if r["count"] > 0] or result[:1]


# ---------------------------------------------------------------------------
# 4. Hourly activity
# ---------------------------------------------------------------------------

async def get_hourly_activity(
    db: AsyncSession,
    org_id: uuid.UUID,
    period_days: int,
) -> List[Dict[str, Any]]:
    """Return conversation counts bucketed by UTC hour-of-day over the period."""

    cids = await _chatbot_ids(db, org_id)
    if not cids:
        return [{"hour": f"{h:02d}:00", "conversations": 0} for h in range(24)]

    since, _ = _window(period_days)

    rows = (await db.execute(
        select(
            func.extract("hour", Conversation.created_at).label("hour"),
            func.count(Conversation.id).label("conversations"),
        )
        .where(
            Conversation.chatbot_id.in_(cids),
            Conversation.created_at >= since,
        )
        .group_by(func.extract("hour", Conversation.created_at))
        .order_by(func.extract("hour", Conversation.created_at))
    )).all()

    # Build a full 24-slot array, filling missing hours with 0
    by_hour = {int(row.hour): int(row.conversations) for row in rows}
    return [
        {"hour": f"{h:02d}:00", "conversations": by_hour.get(h, 0)}
        for h in range(24)
    ]
