"""
`ArtifactRepository.get_latest_for_conversation` (Editable Artifacts' default "what am I editing"
target) and the `parent_artifact_id`/`version` lineage columns — both already existed as columns
but were never exercised by any code path before this increment (see the plan's own "found before
designing anything" note). Runs against the real dev DB (same fixture org every other real-infra
test in this session uses) so `get_latest_for_conversation`'s real `ORDER BY created_at DESC`
behavior is proven, not assumed. Each test creates its own conversation/artifacts and cleans them
up (children before parents — `artifacts.parent_artifact_id`/`conversation_id` are real FKs with no
cascade).
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from app.core.database import async_session
from app.models.conversation import Conversation
from app.repositories.artifact_repo import ArtifactRepository
from app.repositories.conversation_repo import ConversationRepository
from app.repositories.tenant_repo import TenantRepository

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org


async def _create_conversation() -> tuple[uuid.UUID, uuid.UUID]:
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(ORG_ID)
        conversation = await ConversationRepository(session).create(tenant_id=tenant.tenant_id, user_id="test-user-1")
        await session.commit()
        return tenant.tenant_id, conversation.conversation_id


async def _delete_conversation(conversation_id: uuid.UUID) -> None:
    async with async_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        if conversation is not None:
            await session.delete(conversation)
            await session.commit()


async def _delete_artifacts(*artifact_ids: uuid.UUID) -> None:
    """Deletes newest-first — a lineage's child row (parent_artifact_id -> an earlier row) must go
    before its parent, since the FK has no ON DELETE CASCADE."""
    from app.models.artifact import Artifact

    async with async_session() as session:
        for artifact_id in reversed(artifact_ids):
            artifact = await session.get(Artifact, artifact_id)
            if artifact is not None:
                await session.delete(artifact)
        await session.commit()


@pytest.mark.asyncio
class TestGetLatestForConversation:
    async def test_returns_none_for_a_conversation_with_no_artifacts(self):
        _, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                latest = await ArtifactRepository(session).get_latest_for_conversation(conversation_id)
            assert latest is None
        finally:
            await _delete_conversation(conversation_id)

    async def test_returns_the_most_recently_created_artifact(self):
        """Two artifacts from separate turns (separate commits, matching real usage —
        `_persist_turn_outcome` commits once per turn) — created_at genuinely differs, so ordering
        is meaningful, not just tiebreak-deterministic."""
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                first = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": ["a"], "rows": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as session:
                second = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="chart",
                    spec={"data": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as session:
                latest = await ArtifactRepository(session).get_latest_for_conversation(conversation_id)
            assert latest is not None
            assert latest.artifact_id == second.artifact_id
        finally:
            await _delete_artifacts(first.artifact_id, second.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_ties_within_one_transaction_are_still_deterministic(self):
        """Same-transaction artifact creation (a single turn producing multiple artifacts) shares
        one `created_at` (Postgres now() is transaction-time) — the artifact_id tiebreaker must
        still make repeated calls return the SAME result, not flip randomly."""
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                repo = ArtifactRepository(session)
                first = await repo.create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": ["a"], "rows": []}, created_by_agent="capability",
                )
                second = await repo.create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="chart",
                    spec={"data": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as session:
                latest_a = await ArtifactRepository(session).get_latest_for_conversation(conversation_id)
            async with async_session() as session:
                latest_b = await ArtifactRepository(session).get_latest_for_conversation(conversation_id)
            assert latest_a.artifact_id == latest_b.artifact_id
            assert latest_a.artifact_id in {first.artifact_id, second.artifact_id}
        finally:
            await _delete_artifacts(first.artifact_id, second.artifact_id)
            await _delete_conversation(conversation_id)


@pytest.mark.asyncio
class TestLineage:
    async def test_a_real_edit_lineage_round_trips_through_get_and_version_increments(self):
        tenant_id, conversation_id = await _create_conversation()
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
                    parent_artifact_id=v1.artifact_id, version=v1.version + 1,
                )
                await session.commit()

            async with async_session() as session:
                fetched = await ArtifactRepository(session).get(v2.artifact_id)
            assert fetched.version == 2
            assert fetched.parent_artifact_id == v1.artifact_id

            async with async_session() as session:
                root = await ArtifactRepository(session).get(fetched.parent_artifact_id)
            assert root.artifact_id == v1.artifact_id
            assert root.version == 1
            assert root.parent_artifact_id is None
        finally:
            await _delete_artifacts(v1.artifact_id, v2.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_get_returns_none_for_an_unknown_id(self):
        async with async_session() as session:
            result = await ArtifactRepository(session).get(uuid.uuid4())
        assert result is None
