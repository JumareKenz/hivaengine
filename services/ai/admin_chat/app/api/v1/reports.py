"""
POST /api/v1/reports/trigger

Manual trigger for clinical intelligence reports. Returns the report text directly.
Guarded by the REPORTING_ENABLED feature flag — returns 404 when the flag is off.
Bypasses idempotency so operators can re-generate without waiting for the next schedule.
"""

from __future__ import annotations

import logging
import sys
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status

logger = logging.getLogger("hiva.reports")

router = APIRouter()


# ── Feature-flag guard ─────────────────────────────────────────────────────────

def _require_reporting():
    """Raise HTTP 404 if REPORTING_ENABLED feature flag is false."""
    sys.path.insert(0, "/opt/hiva/services/ai")
    try:
        from shared.feature_flags import flags
        if not flags.reporting_enabled:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not found",
            )
    except HTTPException:
        raise
    except Exception:
        # If the flags module is unavailable, allow through rather than hard-block
        pass


# ── Endpoint ───────────────────────────────────────────────────────────────────

@router.post(
    "/trigger",
    summary="Manually trigger a clinical intelligence report",
    status_code=status.HTTP_200_OK,
)
async def trigger_report(
    report_type: str = Query(
        "daily",
        description="Report type: 'daily' (flash) or 'weekly' (LLM summary)",
    ),
    _guard: None = Depends(_require_reporting),
):
    """
    Generate a clinical report on demand.

    - **daily** — assembles yesterday's stats + anomaly highlights (<1,000 chars)
    - **weekly** — calls Groq (llama-3.1-8b-instant) for a 3-paragraph briefing (<400 words)

    Idempotency is **bypassed** — the report is generated fresh every call and
    **not** persisted to the log table. Use this endpoint for testing and
    ad-hoc delivery; the scheduler handles production sends.

    Requires `REPORTING_ENABLED=true` in the environment.
    """
    if report_type not in ("daily", "weekly"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="report_type must be 'daily' or 'weekly'",
        )

    try:
        if report_type == "daily":
            from app.services.clinical_reporting import generate_daily_flash
            report_date = (date.today() - timedelta(days=1)).isoformat()
            content = await generate_daily_flash(report_date)
            meta = {"report_date": report_date}
        else:
            from app.services.clinical_reporting import generate_weekly_summary
            today = date.today()
            week_start = (today - timedelta(days=today.weekday())).isoformat()
            content = await generate_weekly_summary()
            meta = {"week_start": week_start}

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Report trigger failed for type=%s: %s", report_type, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Report generation failed: {exc}",
        )

    return {
        "report_type": report_type,
        "content": content,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "idempotency_bypassed": True,
        **meta,
    }
