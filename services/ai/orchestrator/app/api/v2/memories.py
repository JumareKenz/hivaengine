"""
The Memory Layer's minimal management surface — gives `recall`/`forget` real external callers,
matching `app/api/v2/connections.py`'s own router shape exactly (no new conventions invented).
`remember`/`update` have no route yet: nothing outside the conversational graph writes a memory
today (app/api/v2/conversations.py's auto-remember is the only producer) — a manual-write route is
real future work, not something to stub out ahead of a genuine need.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.graph_state import UserContext
from app.memory.postgres_store import get_memory_store
from app.repositories.tenant_repo import TenantRepository

router = APIRouter(prefix="/api/v2", tags=["memories"])


@router.get("/memories")
async def recall_memories(
    query: str,
    kind: str | None = None,
    limit: int = 5,
    workspace_id: str | None = None,
    user: UserContext = Depends(get_current_user),
) -> list[dict]:
    records = await get_memory_store().recall(
        tenant_id=user.tenant_id, user_id=user.user_id, query=query, kind=kind, limit=limit,
        workspace_id=workspace_id,
    )
    return [r.model_dump(mode="json") for r in records]


@router.delete("/memories/{memory_id}", status_code=204)
async def forget_memory(
    memory_id: uuid.UUID,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    # Ownership check before delete — same posture as connections.py's DELETE route (a caller may
    # only forget their own tenant's memories, never guess another tenant's id and delete theirs).
    tenant = await TenantRepository(db).get_by_chatbot_platform_org_id(user.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    row = (
        await db.execute(text("SELECT tenant_id FROM memories WHERE memory_id = :id"), {"id": str(memory_id)})
    ).one_or_none()
    if row is None or row.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Memory not found")
    await get_memory_store().forget(str(memory_id))
