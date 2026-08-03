"""
The Event Bus's first real read surface — proof the whole pipeline works, not just the consumer in
isolation: real capability events, published by app/fabric/host.py, consumed by
scripts/analytics_event_consumer.py, land here as real `activity_events` rows, queryable per
tenant. Same router shape as app/api/v2/memories.py — no new conventions invented.
"""

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.graph_state import UserContext
from app.models.activity_event import ActivityEvent
from app.repositories.tenant_repo import TenantRepository

router = APIRouter(prefix="/api/v2", tags=["analytics"])


class ActivityEventOut(BaseModel):
    id: str
    event_type: str
    capability: str | None
    capability_version: str | None
    correlation_id: str | None
    actor_id: str | None
    occurred_at: datetime
    received_at: datetime


@router.get("/analytics/activity", response_model=list[ActivityEventOut])
async def list_activity(
    event_type: str | None = None,
    limit: int = 50,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ActivityEventOut]:
    tenant = await TenantRepository(db).get_by_chatbot_platform_org_id(user.tenant_id)
    if tenant is None:
        return []  # no capability event could have resolved to a tenant that doesn't exist yet

    stmt = select(ActivityEvent).where(ActivityEvent.tenant_id == tenant.tenant_id)
    if event_type is not None:
        stmt = stmt.where(ActivityEvent.event_type == event_type)
    stmt = stmt.order_by(ActivityEvent.received_at.desc()).limit(limit)

    rows = (await db.execute(stmt)).scalars().all()
    return [
        ActivityEventOut(
            id=str(r.id), event_type=r.event_type, capability=r.capability,
            capability_version=r.capability_version, correlation_id=r.correlation_id,
            actor_id=r.actor_id, occurred_at=r.occurred_at, received_at=r.received_at,
        )
        for r in rows
    ]
