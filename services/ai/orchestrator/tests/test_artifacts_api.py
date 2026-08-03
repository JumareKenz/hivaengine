"""
Route-level tests for app/api/v2/artifacts.py — runs against the real dev DB, same posture as
test_workspaces_api.py, since these routes go straight through ArtifactRepository/TenantRepository
with no DB-free fake available. Each test creates its own tenant/conversation/artifact rows and
cleans them up (children before parents — no cascade on these FKs).
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest
from fastapi import HTTPException

from app.api.v2.artifacts import get_artifact, get_artifact_history
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.models.conversation import Conversation
from app.repositories.artifact_repo import ArtifactRepository
from app.repositories.conversation_repo import ConversationRepository
from app.repositories.tenant_repo import TenantRepository

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
OTHER_ORG_ID = "artifacts-api-test-other-org"  # a distinct tenant, created on demand by these tests


def _user(tenant_id: str = ORG_ID) -> UserContext:
    return UserContext(user_id="test-user-1", tenant_id=tenant_id, roles=["org_admin"])


async def _create_conversation(tenant_id: uuid.UUID) -> uuid.UUID:
    async with async_session() as session:
        conversation = await ConversationRepository(session).create(tenant_id=tenant_id, user_id="test-user-1")
        await session.commit()
        return conversation.conversation_id


async def _delete_conversation(conversation_id: uuid.UUID) -> None:
    async with async_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        if conversation is not None:
            await session.delete(conversation)
            await session.commit()


async def _delete_artifacts(*artifact_ids: uuid.UUID) -> None:
    from app.models.artifact import Artifact

    async with async_session() as session:
        for artifact_id in reversed(artifact_ids):
            artifact = await session.get(Artifact, artifact_id)
            if artifact is not None:
                await session.delete(artifact)
        await session.commit()


async def _tenant_id(org_id: str) -> uuid.UUID:
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        await session.commit()
        return tenant.tenant_id


@pytest.mark.asyncio
class TestGetArtifact:
    async def test_returns_the_real_artifact(self):
        tenant_id = await _tenant_id(ORG_ID)
        conversation_id = await _create_conversation(tenant_id)
        try:
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": ["a"], "rows": [{"a": 1}]}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as db:
                out = await get_artifact(created.artifact_id, user=_user(), db=db)
            assert out.artifact_id == str(created.artifact_id)
            assert out.type == "table"
            assert out.version == 1
            assert out.parent_artifact_id is None
            assert out.spec == {"columns": ["a"], "rows": [{"a": 1}]}
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_unknown_artifact_id_is_404(self):
        async with async_session() as db:
            with pytest.raises(HTTPException) as exc_info:
                await get_artifact(uuid.uuid4(), user=_user(), db=db)
        assert exc_info.value.status_code == 404

    async def test_a_different_tenants_artifact_is_404(self):
        other_tenant_id = await _tenant_id(OTHER_ORG_ID)
        other_conversation_id = await _create_conversation(other_tenant_id)
        try:
            async with async_session() as session:
                other_artifact = await ArtifactRepository(session).create(
                    tenant_id=other_tenant_id, conversation_id=other_conversation_id, type="table",
                    spec={"columns": [], "rows": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as db:
                with pytest.raises(HTTPException) as exc_info:
                    await get_artifact(other_artifact.artifact_id, user=_user(ORG_ID), db=db)
            assert exc_info.value.status_code == 404
        finally:
            await _delete_artifacts(other_artifact.artifact_id)
            await _delete_conversation(other_conversation_id)


@pytest.mark.asyncio
class TestGetArtifactHistory:
    async def test_walks_a_real_lineage_newest_first(self):
        tenant_id = await _tenant_id(ORG_ID)
        conversation_id = await _create_conversation(tenant_id)
        try:
            async with async_session() as session:
                repo = ArtifactRepository(session)
                v1 = await repo.create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="document",
                    spec={"filename": "r.pdf"}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as session:
                repo = ArtifactRepository(session)
                v2 = await repo.create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="document",
                    spec={"filename": "r.pptx"}, created_by_agent="capability",
                    parent_artifact_id=v1.artifact_id, version=2,
                )
                await session.commit()

            async with async_session() as db:
                history = await get_artifact_history(v2.artifact_id, user=_user(), db=db)
            assert [a.artifact_id for a in history] == [str(v2.artifact_id), str(v1.artifact_id)]
            assert [a.version for a in history] == [2, 1]
        finally:
            await _delete_artifacts(v1.artifact_id, v2.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_history_of_an_artifact_with_no_parent_is_just_itself(self):
        tenant_id = await _tenant_id(ORG_ID)
        conversation_id = await _create_conversation(tenant_id)
        try:
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": [], "rows": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as db:
                history = await get_artifact_history(created.artifact_id, user=_user(), db=db)
            assert [a.artifact_id for a in history] == [str(created.artifact_id)]
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_unknown_artifact_id_is_404(self):
        async with async_session() as db:
            with pytest.raises(HTTPException) as exc_info:
                await get_artifact_history(uuid.uuid4(), user=_user(), db=db)
        assert exc_info.value.status_code == 404
