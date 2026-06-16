"""
Portal APScheduler singleton.

Manages recurring HIVA Agent report jobs stored in hiva_schedules.
Started at application startup; survives hot-reloads by persisting
schedule records to the platform DB and recovering them at boot.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("hiva.portal_scheduler")

_scheduler = None


def get_portal_scheduler():
    return _scheduler


def initialize_portal_scheduler():
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    global _scheduler
    _scheduler = AsyncIOScheduler(timezone="UTC")
    _scheduler.start()
    logger.info("Portal scheduler started")
    return _scheduler


async def recover_schedules(platform_pool) -> int:
    """
    Re-add all active hiva_schedules rows as APScheduler jobs.
    Called once at startup after the scheduler and platform DB are both ready.
    Returns the number of jobs recovered.
    """
    scheduler = get_portal_scheduler()
    if not scheduler:
        return 0

    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                "SELECT * FROM hiva_schedules WHERE is_active = TRUE"
            )
    except Exception as exc:
        logger.warning("Schedule recovery DB query failed: %s", exc)
        return 0

    count = 0
    for row in rows:
        try:
            _add_job(scheduler, dict(row))
            count += 1
        except Exception as exc:
            logger.warning("Failed to recover schedule %s: %s", row["id"], exc)

    logger.info("Portal scheduler recovered %d active schedules", count)
    return count


def add_schedule_job(schedule_row: dict) -> None:
    """Add a single schedule job from a freshly created DB row."""
    scheduler = get_portal_scheduler()
    if not scheduler:
        logger.warning("Portal scheduler not initialized — job %s not added", schedule_row["id"])
        return
    _add_job(scheduler, schedule_row)


def remove_schedule_job(schedule_id: str) -> None:
    """Remove a job by schedule ID (idempotent)."""
    scheduler = get_portal_scheduler()
    if not scheduler:
        return
    job_id = f"portal_schedule_{schedule_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
        logger.debug("Removed portal schedule job %s", schedule_id)


def _add_job(scheduler, row: dict) -> None:
    from apscheduler.triggers.cron import CronTrigger

    schedule_id = row["id"]
    schedule_type = row["schedule_type"]
    hour = row["hour"]
    minute = row.get("minute", 0)
    tz = row.get("timezone") or "UTC"
    job_id = f"portal_schedule_{schedule_id}"

    if schedule_type == "daily":
        trigger = CronTrigger(hour=hour, minute=minute, timezone=tz)
    elif schedule_type == "weekly":
        trigger = CronTrigger(
            day_of_week="mon", hour=hour, minute=minute, timezone=tz
        )
    else:
        logger.warning("Unknown schedule_type '%s' for schedule %s", schedule_type, schedule_id)
        return

    scheduler.add_job(
        _run_scheduled_report,
        trigger=trigger,
        id=job_id,
        name=f"HIVA report schedule {schedule_id}",
        kwargs={"schedule_id": schedule_id},
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.debug("Scheduled portal job %s (%s %02d:%02d %s)", schedule_id, schedule_type, hour, minute, tz)


async def _run_scheduled_report(schedule_id: str) -> None:
    """
    Execute a scheduled HIVA Agent report.
    Updates last_run_at regardless of outcome; records errors to last_run_error.
    """
    from app.core.platform_db import get_platform_db, is_platform_db_available

    logger.info("Running scheduled report for schedule_id=%s", schedule_id)
    error_msg: Optional[str] = None

    try:
        # Placeholder: wire actual report generation here
        # e.g. fetch DHIS2 data → generate PDF → send via Telegram
        pass
    except Exception as exc:
        error_msg = str(exc)
        logger.error("Scheduled report %s failed: %s", schedule_id, exc)

    if not is_platform_db_available():
        return

    now = datetime.now(timezone.utc).isoformat()
    try:
        async with get_platform_db().acquire() as db:
            await db.execute(
                """
                UPDATE hiva_schedules
                   SET last_run_at    = $1,
                       last_run_error = $2,
                       updated_at     = $1
                 WHERE id = $3
                """,
                now, error_msg, schedule_id,
            )
    except Exception as exc:
        logger.warning("Failed to update last_run_at for schedule %s: %s", schedule_id, exc)
