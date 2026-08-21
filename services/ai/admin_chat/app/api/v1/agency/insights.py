"""
/api/v1/agency/insights – Pre-built insight generation endpoint.

Endpoint
────────
POST /api/v1/agency/insights/generate

Runs a deterministic aggregation query against the org's registered database
and narrates the results with an LLM summary.

Rate limiting
─────────────
Sliding window: settings.ORG_INSIGHT_RATE_LIMIT_PER_HOUR per org per hour.
Returns HTTP 429 with X-RateLimit-* headers when exceeded.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Response, status

from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.models.org import InsightGenerateIn, InsightResponse

from .auth import OrgUser, debit_hiu_action, require_org_member_scoped

# meter=False: this route's real cost depends on body.insight_type, known only after the request
# is parsed — too late for a Depends()-level dependency. The handler debits explicitly below via
# debit_hiu_action() once it knows which of the five insight types was requested.
_require_hivalink = require_org_member_scoped("hivalink", meter=False)

# insight_type -> (category, action). monthly_summary/top_diagnoses are KPI-tier reads;
# claims_trend is a direct match for Analytics Intelligence's trend_analysis; facility_performance
# compares multiple facilities against each other (cross_program_analysis); anomaly_detection is
# a statistical outlier check ("claims 3sigma above average"), matching Data Quality
# Intelligence's outlier_detection rather than the continuous-monitoring-flavored anomaly
# detection under Monitoring & Alert Intelligence (this is a one-off query, not a standing watch).
_INSIGHT_HIU_ACTIONS: dict[str, tuple[str, str]] = {
    "monthly_summary": ("analytics_intelligence", "kpi_analysis"),
    "top_diagnoses": ("analytics_intelligence", "kpi_analysis"),
    "claims_trend": ("analytics_intelligence", "trend_analysis"),
    "facility_performance": ("analytics_intelligence", "cross_program_analysis"),
    "anomaly_detection": ("data_quality_intelligence", "outlier_detection"),
}

logger = logging.getLogger("hiva.agency.insights")

router = APIRouter()


@router.post(
    "/generate",
    response_model=InsightResponse,
    summary="Generate a pre-built insight for an org DB",
    status_code=status.HTTP_200_OK,
)
async def generate_insight(
    body: InsightGenerateIn,
    response: Response,
    user: OrgUser = Depends(_require_hivalink),
) -> InsightResponse:
    """
    Runs a deterministic aggregation query against the org's database and
    narrates the results with an LLM summary.

    Use ``insight_type`` to select the analysis:
    - ``monthly_summary``      — Claims volume and approval rate for the current month
    - ``top_diagnoses``        — Top 10 diagnosis codes by frequency (last 90 days)
    - ``claims_trend``         — Month-over-month claims volume (last 12 months)
    - ``facility_performance`` — Top facilities by approval rate and volume (last 30 days)
    - ``anomaly_detection``    — Claims 3σ above average amount (last 90 days)
    """
    # ── Guard: platform DB required for full org path ─────────────────────────
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database is not configured. Contact your administrator.",
        )

    # ── HIU metering: this route's cost depends on which insight_type was requested (see
    # _INSIGHT_HIU_ACTIONS above) — an unrecognized insight_type isn't charged here; the engine
    # call below returns its own clean error for that, same as before this metering existed.
    hiu_action = _INSIGHT_HIU_ACTIONS.get(body.insight_type)
    if hiu_action:
        await debit_hiu_action(user, "hivalink", category=hiu_action[0], action=hiu_action[1])

    # ── Per-org rate limiting ─────────────────────────────────────────────────
    redis_client = _get_redis()
    platform_pool = get_platform_db() if is_platform_db_available() else None

    from app.core.rate_limiter import get_org_rate_limits
    _, insight_limit = await get_org_rate_limits(
        org_id=user.org_id,
        platform_pool=platform_pool,
        redis_client=redis_client,
        default_chat=settings.ORG_CHAT_RATE_LIMIT_PER_HOUR,
        default_insight=settings.ORG_INSIGHT_RATE_LIMIT_PER_HOUR,
    )

    allowed, remaining, reset_after = await _check_rate_limit(
        redis_client, user.org_id, "insights", insight_limit
    )
    response.headers["X-RateLimit-Limit"] = str(insight_limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["X-RateLimit-Reset"] = str(reset_after)

    if not allowed:
        try:
            from app.core.prometheus_metrics import agency_metrics
            agency_metrics.record_rate_limit_hit(org_id=user.org_id, endpoint="insights")
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded: {insight_limit} insight requests per hour. "
                f"Retry after {reset_after}s."
            ),
        )

    # ── Run insight engine ────────────────────────────────────────────────────
    try:
        from app.services.insights_engine import InsightsEngine
        from app.core.connection_manager import get_connection_manager
        from app.core.credential_crypto import get_crypto

        engine = InsightsEngine(
            platform_pool=get_platform_db(),
            connection_manager=get_connection_manager(),
            crypto=get_crypto(),
        )
        result = await engine.generate(
            insight_type=body.insight_type,
            org_id=user.org_id,
            user_id=user.user_id,
            connection_id=body.connection_id,
            period=body.period,
            dimensions=body.dimensions,
            format=body.format,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "InsightsEngine error for org %s type %s: %s",
            user.org_id, body.insight_type, exc, exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Insight generation failed: {exc}",
        )

    if "error" in result and result["error"]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=result["error"],
        )

    return InsightResponse(
        insight_id=result["insight_id"],
        insight_type=result["insight_type"],
        narrative=result.get("narrative"),
        key_metrics=result.get("key_metrics"),
        generated_at=result["generated_at"],
        execution_ms=result["execution_ms"],
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_redis():
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache and cache.is_available:
            return cache._client
    except Exception:
        pass
    return None


async def _check_rate_limit(redis_client, org_id: str, action: str, limit: int):
    from app.core.rate_limiter import check_and_record
    return await check_and_record(
        redis_client,
        org_id=org_id,
        action=action,
        limit=limit,
        window_seconds=3600,
    )
