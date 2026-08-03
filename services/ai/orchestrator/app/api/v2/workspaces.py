"""
Workspace Context — the real entity `conversations.project_id` always implied but never had (see
app/models/workspace.py). Same router shape as connections.py/memories.py, no new conventions.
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
from app.repositories.workspace_repo import WorkspaceRepository

router = APIRouter(prefix="/api/v2", tags=["workspaces"])


class CreateWorkspaceRequest(BaseModel):
    name: str


class WorkspaceOut(BaseModel):
    workspace_id: str
    name: str
    created_by: str
    created_at: str


class ArtifactOut(BaseModel):
    artifact_id: str
    type: str
    version: int
    spec: dict
    created_by_agent: str
    created_at: str


@router.post("/workspaces", response_model=WorkspaceOut)
async def create_workspace(
    body: CreateWorkspaceRequest,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceOut:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    workspace = await WorkspaceRepository(db).create(tenant_id=tenant.tenant_id, name=body.name, created_by=user.user_id)
    await db.commit()
    return WorkspaceOut(
        workspace_id=str(workspace.workspace_id), name=workspace.name,
        created_by=workspace.created_by, created_at=workspace.created_at.isoformat(),
    )


@router.get("/workspaces", response_model=list[WorkspaceOut])
async def list_workspaces(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[WorkspaceOut]:
    tenant = await TenantRepository(db).get_by_chatbot_platform_org_id(user.tenant_id)
    if tenant is None:
        return []
    workspaces = await WorkspaceRepository(db).list_for_tenant(tenant.tenant_id)
    return [
        WorkspaceOut(
            workspace_id=str(w.workspace_id), name=w.name, created_by=w.created_by,
            created_at=w.created_at.isoformat(),
        )
        for w in workspaces
    ]


@router.get("/workspaces/{workspace_id}/artifacts", response_model=list[ArtifactOut])
async def list_workspace_artifacts(
    workspace_id: uuid.UUID,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ArtifactOut]:
    tenant = await TenantRepository(db).get_by_chatbot_platform_org_id(user.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    workspace = await WorkspaceRepository(db).get(workspace_id)
    if workspace is None or workspace.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Workspace not found")

    artifacts = await ArtifactRepository(db).list_by_workspace(tenant.tenant_id, workspace_id)
    return [
        ArtifactOut(
            artifact_id=str(a.artifact_id), type=a.type, version=a.version, spec=a.spec,
            created_by_agent=a.created_by_agent, created_at=a.created_at.isoformat(),
        )
        for a in artifacts
    ]
