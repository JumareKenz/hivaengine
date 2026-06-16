"""
HIVA Agent: Report Job Scheduler API

POST   /api/v1/portal/reports/jobs              - Create new report job
GET    /api/v1/portal/reports/jobs              - List user's jobs
PATCH  /api/v1/portal/reports/jobs/:id          - Update job config/schedule/status
DELETE /api/v1/portal/reports/jobs/:id          - Delete job
POST   /api/v1/portal/reports/jobs/:id/run      - Immediately queue job for execution
GET    /api/v1/portal/reports/jobs/:id/runs     - List execution history
GET    /api/v1/portal/reports/runs/:run_id/download - Download report file

Auth: require_org_member. Job ownership verified before all operations.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member
from app.core.platform_db import get_platform_db, is_platform_db_available

logger = logging.getLogger("hiva.portal.report_jobs")

router = APIRouter()


# ── Helpers ──────────────────────────────────────────────────────────────────


def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


def _compute_next_run_at(schedule_cron: str) -> Optional[datetime]:
    """
    Compute next run timestamp from a cron expression.
    Uses croniter library if available, otherwise returns None.
    """
    try:
        from croniter import croniter
        now = datetime.now(timezone.utc)
        cron = croniter(schedule_cron, now)
        return cron.get_next(datetime)
    except ImportError:
        logger.warning("croniter not installed — next_run_at will be NULL")
        return None
    except Exception as exc:
        logger.error(f"Failed to compute next run time for cron '{schedule_cron}': {exc}")
        return None


# ── Models ───────────────────────────────────────────────────────────────────


class ReportJobCreateIn(BaseModel):
    connection_id: str
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    schedule_cron: str = Field(..., description="Cron expression (e.g., '0 8 * * MON')")
    schedule_label: str = Field(..., description="Human-readable label (e.g., 'Every Monday at 8 AM')")
    output_format: str = Field("pdf", description="pdf | excel")
    report_config: Dict[str, Any] = Field(
        default_factory=dict,
        description='{"orgUnits": ["..."], "periods": ["..."], "indicators": ["..."], "dataElements": ["..."]}'
    )
    notification_channels: List[str] = Field(default_factory=lambda: ["in_app"], description='["email", "in_app"]')
    recipients: List[str] = Field(default_factory=list, description="Email addresses for email notifications")


class ReportJobOut(BaseModel):
    id: str
    name: str
    description: Optional[str]
    status: str
    schedule_cron: str
    schedule_label: str
    output_format: str
    report_config: Dict[str, Any]
    notification_channels: List[str]
    recipients: List[str]
    last_run_at: Optional[str]
    last_run_status: Optional[str]
    next_run_at: Optional[str]
    created_at: str
    updated_at: str


class ReportJobListOut(BaseModel):
    jobs: List[ReportJobOut]


class ReportJobUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    status: Optional[str] = Field(None, description="draft | active | paused")
    schedule_cron: Optional[str] = None
    schedule_label: Optional[str] = None
    output_format: Optional[str] = Field(None, description="pdf | excel")
    report_config: Optional[Dict[str, Any]] = None
    notification_channels: Optional[List[str]] = None
    recipients: Optional[List[str]] = None


class ReportJobDeleteOut(BaseModel):
    deleted: bool


class ReportRunTriggerOut(BaseModel):
    run_id: str
    status: str


class ReportRunItem(BaseModel):
    id: str
    job_id: str
    status: str
    started_at: str
    completed_at: Optional[str]
    duration_ms: Optional[int]
    error_message: Optional[str]
    output_file_url: Optional[str]


class ReportRunListOut(BaseModel):
    runs: List[ReportRunItem]


# ── Endpoint 1: Create Job ──────────────────────────────────────────────────


@router.post(
    "/reports/jobs",
    response_model=ReportJobOut,
    summary="Create a new report job",
)
async def create_job(
    body: ReportJobCreateIn,
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> ReportJobOut:
    """
    Create a scheduled report job.

    The job starts in 'draft' status. Set status='active' to enable scheduling.
    """
    import json

    pool = get_platform_db()
    job_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    next_run_at = _compute_next_run_at(body.schedule_cron)

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO report_jobs
                (id, user_id, org_id, connection_id, name, description, status,
                 schedule_cron, schedule_label, output_format, report_config,
                 notification_channels, recipients, next_run_at, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $15)
            """,
            job_id,
            user.user_id,
            user.org_id,
            body.connection_id,
            body.name,
            body.description,
            "draft",
            body.schedule_cron,
            body.schedule_label,
            body.output_format,
            json.dumps(body.report_config),
            json.dumps(body.notification_channels),
            json.dumps(body.recipients),
            next_run_at,
            now,
        )

    return ReportJobOut(
        id=job_id,
        name=body.name,
        description=body.description,
        status="draft",
        schedule_cron=body.schedule_cron,
        schedule_label=body.schedule_label,
        output_format=body.output_format,
        report_config=body.report_config,
        notification_channels=body.notification_channels,
        recipients=body.recipients,
        last_run_at=None,
        last_run_status=None,
        next_run_at=next_run_at.isoformat() if next_run_at else None,
        created_at=now.isoformat(),
        updated_at=now.isoformat(),
    )


# ── Endpoint 2: List Jobs ───────────────────────────────────────────────────


@router.get(
    "/reports/jobs",
    response_model=ReportJobListOut,
    summary="List all jobs for authenticated user",
)
async def list_jobs(
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> ReportJobListOut:
    """
    List all report jobs belonging to the authenticated user.
    """
    pool = get_platform_db()

    async with pool.acquire() as db:
        rows = await db.fetch(
            """
            SELECT
                id, name, description, status, schedule_cron, schedule_label,
                output_format, report_config, notification_channels, recipients,
                last_run_at, last_run_status, next_run_at, created_at, updated_at
            FROM report_jobs
            WHERE user_id = $1
            ORDER BY updated_at DESC
            """,
            user.user_id,
        )

    import json

    jobs = [
        ReportJobOut(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            status=row["status"],
            schedule_cron=row["schedule_cron"],
            schedule_label=row["schedule_label"],
            output_format=row["output_format"],
            report_config=json.loads(row["report_config"]) if isinstance(row["report_config"], str) else row["report_config"],
            notification_channels=json.loads(row["notification_channels"]) if isinstance(row["notification_channels"], str) else row["notification_channels"],
            recipients=json.loads(row["recipients"]) if isinstance(row["recipients"], str) else row["recipients"],
            last_run_at=row["last_run_at"].isoformat() if row["last_run_at"] else None,
            last_run_status=row["last_run_status"],
            next_run_at=row["next_run_at"].isoformat() if row["next_run_at"] else None,
            created_at=row["created_at"].isoformat(),
            updated_at=row["updated_at"].isoformat(),
        )
        for row in rows
    ]

    return ReportJobListOut(jobs=jobs)


# ── Endpoint 3: Update Job ──────────────────────────────────────────────────


@router.patch(
    "/reports/jobs/{job_id}",
    response_model=ReportJobOut,
    summary="Update job config, schedule, or status",
)
async def update_job(
    job_id: str,
    body: ReportJobUpdateIn,
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> ReportJobOut:
    """
    Update a report job's configuration.

    If schedule_cron changes, next_run_at is recomputed.
    Returns 403 if job belongs to a different user.
    """
    pool = get_platform_db()

    # Verify ownership
    async with pool.acquire() as db:
        owner_id = await db.fetchval(
            "SELECT user_id FROM report_jobs WHERE id = $1",
            job_id,
        )

    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )

    if owner_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Job does not belong to your user account",
        )

    # Build SET clause
    updates = []
    params = []
    param_idx = 1

    if body.name is not None:
        updates.append(f"name = ${param_idx}")
        params.append(body.name)
        param_idx += 1

    if body.description is not None:
        updates.append(f"description = ${param_idx}")
        params.append(body.description)
        param_idx += 1

    if body.status is not None:
        updates.append(f"status = ${param_idx}")
        params.append(body.status)
        param_idx += 1

    if body.schedule_cron is not None:
        updates.append(f"schedule_cron = ${param_idx}")
        params.append(body.schedule_cron)
        param_idx += 1
        # Recompute next_run_at
        next_run_at = _compute_next_run_at(body.schedule_cron)
        updates.append(f"next_run_at = ${param_idx}")
        params.append(next_run_at)
        param_idx += 1

    if body.schedule_label is not None:
        updates.append(f"schedule_label = ${param_idx}")
        params.append(body.schedule_label)
        param_idx += 1

    if body.output_format is not None:
        updates.append(f"output_format = ${param_idx}")
        params.append(body.output_format)
        param_idx += 1

    if body.report_config is not None:
        import json
        updates.append(f"report_config = ${param_idx}")
        params.append(json.dumps(body.report_config))
        param_idx += 1

    if body.notification_channels is not None:
        import json
        updates.append(f"notification_channels = ${param_idx}")
        params.append(json.dumps(body.notification_channels))
        param_idx += 1

    if body.recipients is not None:
        import json
        updates.append(f"recipients = ${param_idx}")
        params.append(json.dumps(body.recipients))
        param_idx += 1

    if not updates:
        # No-op PATCH
        async with pool.acquire() as db:
            row = await db.fetchrow(
                """
                SELECT
                    id, name, description, status, schedule_cron, schedule_label,
                    output_format, report_config, notification_channels, recipients,
                    last_run_at, last_run_status, next_run_at, created_at, updated_at
                FROM report_jobs
                WHERE id = $1
                """,
                job_id,
            )
    else:
        # Always update updated_at
        now = datetime.now(timezone.utc)
        updates.append(f"updated_at = ${param_idx}")
        params.append(now)
        param_idx += 1

        params.append(job_id)

        async with pool.acquire() as db:
            await db.execute(
                f"""
                UPDATE report_jobs
                SET {', '.join(updates)}
                WHERE id = ${param_idx}
                """,
                *params,
            )

            row = await db.fetchrow(
                """
                SELECT
                    id, name, description, status, schedule_cron, schedule_label,
                    output_format, report_config, notification_channels, recipients,
                    last_run_at, last_run_status, next_run_at, created_at, updated_at
                FROM report_jobs
                WHERE id = $1
                """,
                job_id,
            )

    import json

    return ReportJobOut(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        status=row["status"],
        schedule_cron=row["schedule_cron"],
        schedule_label=row["schedule_label"],
        output_format=row["output_format"],
        report_config=json.loads(row["report_config"]) if isinstance(row["report_config"], str) else row["report_config"],
        notification_channels=json.loads(row["notification_channels"]) if isinstance(row["notification_channels"], str) else row["notification_channels"],
        recipients=json.loads(row["recipients"]) if isinstance(row["recipients"], str) else row["recipients"],
        last_run_at=row["last_run_at"].isoformat() if row["last_run_at"] else None,
        last_run_status=row["last_run_status"],
        next_run_at=row["next_run_at"].isoformat() if row["next_run_at"] else None,
        created_at=row["created_at"].isoformat(),
        updated_at=row["updated_at"].isoformat(),
    )


# ── Endpoint 4: Delete Job ──────────────────────────────────────────────────


@router.delete(
    "/reports/jobs/{job_id}",
    response_model=ReportJobDeleteOut,
    summary="Delete a report job",
)
async def delete_job(
    job_id: str,
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> ReportJobDeleteOut:
    """
    Delete a report job and all its runs (CASCADE).

    Returns 403 if job belongs to a different user.
    """
    pool = get_platform_db()

    # Verify ownership
    async with pool.acquire() as db:
        owner_id = await db.fetchval(
            "SELECT user_id FROM report_jobs WHERE id = $1",
            job_id,
        )

    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )

    if owner_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Job does not belong to your user account",
        )

    # Delete job (CASCADE deletes runs)
    async with pool.acquire() as db:
        await db.execute(
            "DELETE FROM report_jobs WHERE id = $1",
            job_id,
        )

    # Cancel scheduled task if scheduler is active
    try:
        from app.services.report_scheduler import cancel_job_task
        cancel_job_task(job_id)
    except Exception as exc:
        logger.warning(f"Failed to cancel scheduler task for job {job_id}: {exc}")

    return ReportJobDeleteOut(deleted=True)


# ── Endpoint 5: Trigger Immediate Run ───────────────────────────────────────


@router.post(
    "/reports/jobs/{job_id}/run",
    response_model=ReportRunTriggerOut,
    summary="Immediately queue job for execution",
)
async def trigger_run(
    job_id: str,
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> ReportRunTriggerOut:
    """
    Immediately queue the job for execution (bypasses schedule).

    Creates a report_run record with status='queued' and returns the run ID.
    """
    pool = get_platform_db()

    # Verify ownership
    async with pool.acquire() as db:
        owner_id = await db.fetchval(
            "SELECT user_id FROM report_jobs WHERE id = $1",
            job_id,
        )

    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )

    if owner_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Job does not belong to your user account",
        )

    # Create run
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO report_runs (id, job_id, status, started_at, created_at)
            VALUES ($1, $2, $3, $4, $4)
            """,
            run_id,
            job_id,
            "queued",
            now,
        )

    # Trigger execution asynchronously
    try:
        from app.services.report_scheduler import execute_report_job_async
        execute_report_job_async(job_id, run_id)
    except Exception as exc:
        logger.error(f"Failed to trigger async execution for job {job_id}: {exc}")
        # Update run status to failed
        async with pool.acquire() as db:
            await db.execute(
                """
                UPDATE report_runs
                SET status = 'failed', error_message = $1, completed_at = NOW()
                WHERE id = $2
                """,
                f"Failed to trigger execution: {exc}",
                run_id,
            )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to trigger job execution: {exc}",
        )

    return ReportRunTriggerOut(run_id=run_id, status="queued")


# ── Endpoint 6: List Runs ───────────────────────────────────────────────────


@router.get(
    "/reports/jobs/{job_id}/runs",
    response_model=ReportRunListOut,
    summary="List execution history for a job",
)
async def list_runs(
    job_id: str,
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> ReportRunListOut:
    """
    List all runs for a job, ordered by most recent first.

    Returns 403 if job belongs to a different user.
    """
    pool = get_platform_db()

    # Verify ownership
    async with pool.acquire() as db:
        owner_id = await db.fetchval(
            "SELECT user_id FROM report_jobs WHERE id = $1",
            job_id,
        )

    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )

    if owner_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Job does not belong to your user account",
        )

    # Fetch runs
    async with pool.acquire() as db:
        rows = await db.fetch(
            """
            SELECT
                id, job_id, status, started_at, completed_at, duration_ms,
                error_message, output_file_url
            FROM report_runs
            WHERE job_id = $1
            ORDER BY created_at DESC
            """,
            job_id,
        )

    runs = [
        ReportRunItem(
            id=row["id"],
            job_id=row["job_id"],
            status=row["status"],
            started_at=row["started_at"].isoformat(),
            completed_at=row["completed_at"].isoformat() if row["completed_at"] else None,
            duration_ms=row["duration_ms"],
            error_message=row["error_message"],
            output_file_url=row["output_file_url"],
        )
        for row in rows
    ]

    return ReportRunListOut(runs=runs)


# ── Endpoint 7: Download Report File ────────────────────────────────────────


@router.get(
    "/reports/runs/{run_id}/download",
    summary="Download report file",
)
async def download_run(
    run_id: str,
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
):
    """
    Download the output file for a completed report run.

    Returns 404 if file does not exist or run failed.
    Returns 403 if run's job belongs to a different user.
    """
    pool = get_platform_db()

    # Fetch run and verify ownership via job
    async with pool.acquire() as db:
        row = await db.fetchrow(
            """
            SELECT rr.output_file_path, rr.status, rj.user_id
            FROM report_runs rr
            JOIN report_jobs rj ON rr.job_id = rj.id
            WHERE rr.id = $1
            """,
            run_id,
        )

    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found",
        )

    if row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Run does not belong to your user account",
        )

    if row["status"] != "success" or not row["output_file_path"]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report file not available (run may have failed or is still running)",
        )

    file_path = row["output_file_path"]

    # Check file exists
    import os
    if not os.path.exists(file_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report file not found on disk",
        )

    # Return file as attachment
    filename = os.path.basename(file_path)
    return FileResponse(
        path=file_path,
        filename=filename,
        media_type="application/octet-stream",
    )
