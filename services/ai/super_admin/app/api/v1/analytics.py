"""Aggregate analytics across the platform."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.models.super_admin import SuperAdmin
from app.schemas.analytics import (
    ChannelBreakdown,
    DailyStats,
    OverviewStats,
    ResponseTimeStats,
    StateAnalytics,
    TopQuery,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


@router.get("/overview", response_model=OverviewStats)
async def overview(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)

    total_conv = (await db.execute(
        text("SELECT COUNT(*) FROM conversations WHERE created_at >= :s").bindparams(s=s)
    )).scalar() or 0

    total_msg = (await db.execute(
        text("SELECT COUNT(*) FROM messages WHERE created_at >= :s").bindparams(s=s)
    )).scalar() or 0

    total_orgs = (await db.execute(text("SELECT COUNT(*) FROM organizations"))).scalar() or 0
    active_orgs = (await db.execute(
        text("SELECT COUNT(*) FROM organizations WHERE is_active = true")
    )).scalar() or 0

    total_chatbots = (await db.execute(text("SELECT COUNT(*) FROM chatbots"))).scalar() or 0
    active_chatbots = (await db.execute(
        text("SELECT COUNT(*) FROM chatbots WHERE status = 'active'")
    )).scalar() or 0

    avg_sat = (await db.execute(
        text("SELECT AVG(satisfaction_rating) FROM conversations "
             "WHERE satisfaction_rating IS NOT NULL AND created_at >= :s").bindparams(s=s)
    )).scalar()

    avg_rt = (await db.execute(
        text("SELECT AVG(retrieval_time_ms + COALESCE(generation_time_ms, 0)) FROM messages "
             "WHERE role = 'assistant' AND retrieval_time_ms IS NOT NULL AND created_at >= :s")
        .bindparams(s=s)
    )).scalar()

    # Channel breakdown
    channel_rows = await db.execute(
        text("SELECT channel, COUNT(*) as cnt FROM conversations "
             "WHERE created_at >= :s GROUP BY channel").bindparams(s=s)
    )
    channel_breakdown = {r["channel"] or "web": int(r["cnt"]) for r in channel_rows.mappings().all()}

    # State breakdown (via org → chatbot → conversation)
    state_rows = await db.execute(
        text("SELECT o.state_code, COUNT(c.id) as cnt FROM conversations c "
             "JOIN chatbots b ON c.chatbot_id = b.id "
             "JOIN organizations o ON b.organization_id = o.id "
             "WHERE c.created_at >= :s GROUP BY o.state_code").bindparams(s=s)
    )
    state_breakdown = {r["state_code"]: int(r["cnt"]) for r in state_rows.mappings().all()}

    return OverviewStats(
        period_days=days,
        total_conversations=total_conv,
        total_messages=total_msg,
        total_organizations=total_orgs,
        active_organizations=active_orgs,
        total_chatbots=total_chatbots,
        active_chatbots=active_chatbots,
        avg_satisfaction=float(avg_sat) if avg_sat else None,
        avg_response_time_ms=float(avg_rt) if avg_rt else None,
        channel_breakdown=channel_breakdown,
        state_breakdown=state_breakdown,
    )


@router.get("/queries/daily", response_model=list[DailyStats])
async def daily_stats(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    rows = await db.execute(
        text(
            "SELECT DATE(created_at) as date, channel, "
            "COUNT(*) as conv_count, SUM(message_count) as msg_count, "
            "AVG(NULL) as avg_rt "
            "FROM conversations WHERE created_at >= :s "
            "GROUP BY DATE(created_at), channel ORDER BY date DESC"
        ).bindparams(s=s)
    )
    data: dict = {}
    for row in rows.mappings().all():
        d = str(row["date"])
        if d not in data:
            data[d] = DailyStats(
                date=d,
                conversation_count=0,
                message_count=0,
                unique_chatbots=0,
                avg_response_time_ms=None,
                channel_breakdown={},
            )
        data[d].conversation_count += int(row["conv_count"] or 0)
        data[d].message_count += int(row["msg_count"] or 0)
        data[d].channel_breakdown[row["channel"] or "web"] = int(row["conv_count"] or 0)
    return list(data.values())


@router.get("/top-queries", response_model=list[TopQuery])
async def top_queries(
    days: int = Query(7, ge=1, le=90),
    limit: int = Query(20, ge=1, le=100),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    rows = await db.execute(
        text(
            "SELECT content, COUNT(*) as cnt, AVG(confidence_score) as avg_conf "
            "FROM messages WHERE role = 'user' AND created_at >= :s "
            "GROUP BY content ORDER BY cnt DESC LIMIT :lim"
        ).bindparams(s=s, lim=limit)
    )
    return [
        TopQuery(
            content=r["content"][:200],
            count=int(r["cnt"]),
            avg_confidence=float(r["avg_conf"]) if r["avg_conf"] else None,
        )
        for r in rows.mappings().all()
    ]


@router.get("/channels", response_model=list[ChannelBreakdown])
async def channel_breakdown(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    total_row = await db.execute(
        text("SELECT COUNT(*) FROM conversations WHERE created_at >= :s").bindparams(s=s)
    )
    total = int(total_row.scalar() or 1)
    rows = await db.execute(
        text("SELECT channel, COUNT(*) as conv_count, SUM(message_count) as msg_count "
             "FROM conversations WHERE created_at >= :s GROUP BY channel").bindparams(s=s)
    )
    result = []
    for r in rows.mappings().all():
        conv_count = int(r["conv_count"] or 0)
        result.append(ChannelBreakdown(
            channel=r["channel"] or "web",
            conversation_count=conv_count,
            message_count=int(r["msg_count"] or 0),
            percentage=round(conv_count / total * 100, 1),
        ))
    return sorted(result, key=lambda x: x.conversation_count, reverse=True)


@router.get("/response-times", response_model=ResponseTimeStats)
async def response_times(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    rows = await db.execute(
        text(
            "SELECT AVG(retrieval_time_ms) as avg_ret, AVG(generation_time_ms) as avg_gen, "
            "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY retrieval_time_ms + "
            "COALESCE(generation_time_ms,0)) as p50, "
            "PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY retrieval_time_ms + "
            "COALESCE(generation_time_ms,0)) as p95, "
            "COUNT(CASE WHEN retrieval_time_ms + COALESCE(generation_time_ms,0) < 2000 "
            "THEN 1 END) as fast_count, "
            "COUNT(CASE WHEN retrieval_time_ms + COALESCE(generation_time_ms,0) > 5000 "
            "THEN 1 END) as slow_count, "
            "COUNT(*) as total_count "
            "FROM messages WHERE role = 'assistant' AND retrieval_time_ms IS NOT NULL "
            "AND created_at >= :s"
        ).bindparams(s=s)
    )
    r = rows.mappings().first()
    if not r or not r["total_count"]:
        total = 1
    else:
        total = int(r["total_count"])

    return ResponseTimeStats(
        period_days=days,
        avg_retrieval_ms=float(r["avg_ret"]) if r and r["avg_ret"] else None,
        avg_generation_ms=float(r["avg_gen"]) if r and r["avg_gen"] else None,
        p50_total_ms=float(r["p50"]) if r and r["p50"] else None,
        p95_total_ms=float(r["p95"]) if r and r["p95"] else None,
        fast_responses_pct=round(int(r["fast_count"] or 0) / total * 100, 1) if r else 0.0,
        slow_responses_pct=round(int(r["slow_count"] or 0) / total * 100, 1) if r else 0.0,
    )


@router.get("/by-state", response_model=list[StateAnalytics])
async def analytics_by_state(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    rows = await db.execute(
        text(
            "SELECT o.state_code, COUNT(DISTINCT o.id) as org_count, "
            "COUNT(DISTINCT b.id) as chatbot_count, "
            "COUNT(DISTINCT c.id) as conv_count, "
            "SUM(c.message_count) as msg_count "
            "FROM organizations o "
            "LEFT JOIN chatbots b ON b.organization_id = o.id "
            "LEFT JOIN conversations c ON c.chatbot_id = b.id AND c.created_at >= :s "
            "GROUP BY o.state_code ORDER BY conv_count DESC NULLS LAST"
        ).bindparams(s=s)
    )
    return [
        StateAnalytics(
            state_code=r["state_code"] or "unknown",
            org_count=int(r["org_count"] or 0),
            chatbot_count=int(r["chatbot_count"] or 0),
            conversation_count=int(r["conv_count"] or 0),
            message_count=int(r["msg_count"] or 0),
        )
        for r in rows.mappings().all()
    ]
