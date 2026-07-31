import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact


class ArtifactRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        type: str,
        spec: dict,
        created_by_agent: str,
        parent_artifact_id: uuid.UUID | None = None,
        source_tool_calls: dict | None = None,
        version: int = 1,
    ) -> Artifact:
        artifact = Artifact(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            parent_artifact_id=parent_artifact_id,
            version=version,
            type=type,
            spec=spec,
            created_by_agent=created_by_agent,
            source_tool_calls=source_tool_calls,
        )
        self.session.add(artifact)
        await self.session.flush()
        return artifact

    async def get(self, artifact_id: uuid.UUID) -> Artifact | None:
        return await self.session.get(Artifact, artifact_id)
