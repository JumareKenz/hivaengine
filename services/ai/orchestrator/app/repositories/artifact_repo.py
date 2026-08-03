import uuid

from sqlalchemy import select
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
        workspace_id: uuid.UUID | None = None,
    ) -> Artifact:
        artifact = Artifact(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            workspace_id=workspace_id,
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

    async def list_by_workspace(self, tenant_id: uuid.UUID, workspace_id: uuid.UUID, limit: int = 50) -> list[Artifact]:
        stmt = (
            select(Artifact)
            .where(Artifact.tenant_id == tenant_id, Artifact.workspace_id == workspace_id)
            .order_by(Artifact.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_latest_for_conversation(self, conversation_id: uuid.UUID) -> Artifact | None:
        """Editable Artifacts' default "what am I editing" target — the current head of a
        conversation's artifact lineage (most recently created), not necessarily the newest
        `version` of any particular chain: a conversation can produce multiple independent
        artifacts, and this is deliberately "whatever was produced most recently" (matching how a
        user says "add another chart" about the thing just discussed), not a per-type lookup.

        Tie-broken by `artifact_id` (found by testing, not assumed): a single turn that produces
        multiple artifacts (`_persist_turn_outcome`'s create loop, e.g. a workflow yielding a
        table + chart + document) inserts them all in one transaction, and Postgres's `now()` — what
        `created_at`'s server_default uses — returns the SAME value for every statement in that
        transaction. Without a tiebreaker, `ORDER BY created_at DESC` alone is non-deterministic
        across ties; this keeps the result stable and reproducible."""
        stmt = (
            select(Artifact)
            .where(Artifact.conversation_id == conversation_id)
            .order_by(Artifact.created_at.desc(), Artifact.artifact_id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()
