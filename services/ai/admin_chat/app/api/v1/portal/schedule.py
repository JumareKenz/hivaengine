"""
HIVA Agent recurring report scheduling.

POST   /api/v1/portal/hiva-agent/schedule          - create schedule
GET    /api/v1/portal/hiva-agent/schedule          - list org's schedules
DELETE /api/v1/portal/hiva-agent/schedule/{id}    - deactivate schedule

Auth: X-API-Key (org_admin).
Schedule records survive restarts — recovered from hiva_schedules at startup.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_admin, require_org_member
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.services.portal_scheduler import add_schedule_job, remove_schedule_job

router = APIRouter()

_VALID_SCHEDULE_TYPES = {"daily", "weekly"}
_VALID_REPORT_TYPES = {"summary", "full", "indicators", "org_units"}


# ── Models ────────────────────────────────────────────────────────────────────

class ScheduleIn(BaseModel):
    connection_id: str = Field(..., description="DHIS2 connection ID to report on")
    connection_type: str = Field("dhis2", pattern=r"^(dhis2|db)$")
    schedule_type: str = Field(..., description="'daily' or 'weekly'")
    hour: int = Field(..., ge=0, le=23, description="UTC hour (0-23) or timezone-local if timezone set")
    minute: int = Field(0, ge=0, le=59)
    timezone: str = Field("UTC", max_length=64)
    report_type: str = Field("summary", description="summary | full | indicators | org_units")


class ScheduleOut(BaseModel):
    id: str
    org_id: str
    connection_id: str
    connection_type: str
    schedule_type: str
    hour: int
    minute: int
    timezone: str
    report_type: str
    is_active: bool
    last_run_at: Optional[str] = None
    last_run_error: Optional[str] = None
    created_at: str
    updated_at: str


# ── Platform DB guard ─────────────────────────────────────────────────────────

def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")


# ── Row → out ─────────────────────────────────────────────────────────────────

def _row_to_out(row: dict) -> ScheduleOut:
    def _iso(v):
        if v is None:
            return None
        if isinstance(v, datetime):
            return v.isoformat()
        return str(v)

    return ScheduleOut(
        id=row["id"],
        org_id=row["org_id"],
        connection_id=row["connection_id"],
        connection_type=row["connection_type"],
        schedule_type=row["schedule_type"],
        hour=row["hour"],
        minute=row["minute"],
        timezone=row["timezone"],
        report_type=row["report_type"],
        is_active=row["is_active"],
        last_run_at=_iso(row.get("last_run_at")),
        last_run_error=row.get("last_run_error"),
        created_at=_iso(row["created_at"]),
        updated_at=_iso(row["updated_at"]),
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post(
    "/hiva-agent/schedule",
    response_model=ScheduleOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a recurring HIVA Agent report schedule",
)
async def create_schedule(
    body: ScheduleIn,
    user: OrgUser = Depends(require_org_admin),
    _: None = Depends(_require_platform_db),
) -> ScheduleOut:
    if body.schedule_type not in _VALID_SCHEDULE_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"schedule_type must be one of: {sorted(_VALID_SCHEDULE_TYPES)}",
        )
    if body.report_type not in _VALID_REPORT_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"report_type must be one of: {sorted(_VALID_REPORT_TYPES)}",
        )

    # Verify connection exists and belongs to org
    await _verify_connection(body.connection_id, user.org_id, body.connection_type)

    pool = get_platform_db()
    sched_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO hiva_schedules
                (id, org_id, connection_id, connection_type, schedule_type,
                 hour, minute, timezone, report_type, is_active,
                 created_by, created_at, updated_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,TRUE,$10,$11,$11)
            """,
            sched_id, user.org_id, body.connection_id, body.connection_type,
            body.schedule_type, body.hour, body.minute, body.timezone,
            body.report_type, user.user_id, now,
        )
        row = await db.fetchrow("SELECT * FROM hiva_schedules WHERE id=$1", sched_id)

    row_dict = dict(row)
    add_schedule_job(row_dict)
    return _row_to_out(row_dict)


@router.get(
    "/hiva-agent/schedule",
    response_model=List[ScheduleOut],
    summary="List HIVA Agent report schedules for the caller's org",
)
async def list_schedules(
    user: OrgUser = Depends(require_org_member),
    _: None = Depends(_require_platform_db),
) -> List[ScheduleOut]:
    pool = get_platform_db()
    async with pool.acquire() as db:
        rows = await db.fetch(
            "SELECT * FROM hiva_schedules WHERE org_id=$1 ORDER BY created_at DESC",
            user.org_id,
        )
    return [_row_to_out(dict(r)) for r in rows]


@router.delete(
    "/hiva-agent/schedule/{sched_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deactivate (soft-delete) a report schedule",
)
async def delete_schedule(
    sched_id: str,
    user: OrgUser = Depends(require_org_admin),
    _: None = Depends(_require_platform_db),
) -> None:
    pool = get_platform_db()
    now = datetime.now(timezone.utc)
    async with pool.acquire() as db:
        result = await db.execute(
            """
            UPDATE hiva_schedules
               SET is_active=FALSE, updated_at=$1
             WHERE id=$2 AND org_id=$3
            """,
            now, sched_id, user.org_id,
        )
    # asyncpg returns "UPDATE N" string
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Schedule not found")

    remove_schedule_job(sched_id)


# ── Helper ────────────────────────────────────────────────────────────────────

async def _verify_connection(conn_id: str, org_id: str, conn_type: str) -> None:
    """Confirm the referenced connection exists and belongs to this org."""
    pool = get_platform_db()
    async with pool.acquire() as db:
        if conn_type == "dhis2":
            row = await db.fetchrow(
                "SELECT id FROM dhis2_connections WHERE id=$1 AND org_id=$2 AND status<>'revoked'",
                conn_id, org_id,
            )
        else:
            row = await db.fetchrow(
                "SELECT id FROM org_db_connections WHERE id=$1 AND org_id=$2 AND status<>'revoked'",
                conn_id, org_id,
            )
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"Connection '{conn_id}' not found for your org",
        )
