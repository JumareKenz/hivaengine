"""
Editable Artifacts' read surface — the "Live Report" panel's data source. `ArtifactRepository.get`
already existed (used internally by workspaces.py's artifact listing and conversations.py's
lineage resolution) but was never exposed via a route; this is that route, same shape as every
other by-id lookup in this codebase (connections.py, memories.py, workspaces.py).
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.graph_state import UserContext
from app.repositories.artifact_repo import ArtifactRepository
from app.repositories.tenant_repo import TenantRepository

router = APIRouter(prefix="/api/v2", tags=["artifacts"])

_MAX_HISTORY_DEPTH = 50
"""Runaway-chain guard, same posture as `_capability_selection.py`'s `_MAX_PLAN_STEPS` — nothing
bounds `parent_artifact_id` depth otherwise (a corrupt/cyclic chain would loop forever)."""


class ArtifactOut(BaseModel):
    artifact_id: str
    type: str
    version: int
    parent_artifact_id: str | None
    spec: dict
    created_by_agent: str
    created_at: str


def _to_out(artifact) -> ArtifactOut:
    return ArtifactOut(
        artifact_id=str(artifact.artifact_id),
        type=artifact.type,
        version=artifact.version,
        parent_artifact_id=str(artifact.parent_artifact_id) if artifact.parent_artifact_id else None,
        spec=artifact.spec,
        created_by_agent=artifact.created_by_agent,
        created_at=artifact.created_at.isoformat(),
    )


async def _get_owned_artifact(artifact_id: uuid.UUID, user: UserContext, db: AsyncSession):
    tenant = await TenantRepository(db).get_by_chatbot_platform_org_id(user.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    artifact = await ArtifactRepository(db).get(artifact_id)
    if artifact is None or artifact.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return artifact


@router.get("/artifacts/{artifact_id}", response_model=ArtifactOut)
async def get_artifact(
    artifact_id: uuid.UUID,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ArtifactOut:
    artifact = await _get_owned_artifact(artifact_id, user, db)
    return _to_out(artifact)


@router.get("/artifacts/{artifact_id}/history", response_model=list[ArtifactOut])
async def get_artifact_history(
    artifact_id: uuid.UUID,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ArtifactOut]:
    """Walks `parent_artifact_id` backward from `artifact_id`, newest first (the given artifact
    itself is index 0) — the real edit lineage, not a guess. Bounded so a corrupt/cyclic chain
    can't loop forever; each hop re-checks tenant ownership, same defensive posture
    `_persist_turn_outcome` already takes when resolving a parent at write time."""
    repo = ArtifactRepository(db)
    artifact = await _get_owned_artifact(artifact_id, user, db)
    chain = [artifact]
    for _ in range(_MAX_HISTORY_DEPTH):
        if artifact.parent_artifact_id is None:
            break
        parent = await repo.get(artifact.parent_artifact_id)
        if parent is None or parent.tenant_id != artifact.tenant_id:
            break
        chain.append(parent)
        artifact = parent
    return [_to_out(a) for a in chain]
