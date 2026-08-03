import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.workspace import Workspace


class WorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, tenant_id: uuid.UUID, name: str, created_by: str) -> Workspace:
        workspace = Workspace(tenant_id=tenant_id, name=name, created_by=created_by)
        self.session.add(workspace)
        await self.session.flush()
        return workspace

    async def get(self, workspace_id: uuid.UUID) -> Workspace | None:
        return await self.session.get(Workspace, workspace_id)

    async def list_for_tenant(self, tenant_id: uuid.UUID) -> list[Workspace]:
        stmt = select(Workspace).where(Workspace.tenant_id == tenant_id).order_by(Workspace.created_at.desc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
