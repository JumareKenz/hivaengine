"""
`recent_artifact_context` (app/artifacts/context.py) — Editable Artifacts' equivalent of
app/memory/recall.py's `recall_memories`. Runs against the real dev DB, same posture as
test_artifact_repo.py, since the projection logic (row capping, never leaking content_base64) is
real behavior worth proving, not just mocked at every call site (as recall_memories itself is —
see test_planner_capability_selection.py).
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from app.artifacts.context import recent_artifact_context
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
    from app.models.artifact import Artifact

    async with async_session() as session:
        for artifact_id in reversed(artifact_ids):
            artifact = await session.get(Artifact, artifact_id)
            if artifact is not None:
                await session.delete(artifact)
        await session.commit()


@pytest.mark.asyncio
class TestRecentArtifactContext:
    async def test_none_for_a_conversation_with_no_artifacts(self):
        _, conversation_id = await _create_conversation()
        try:
            result = await recent_artifact_context(str(conversation_id))
            assert result is None
        finally:
            await _delete_conversation(conversation_id)

    async def test_projects_a_document_artifacts_source_fields(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="document",
                    spec={
                        "filename": "r.pdf", "content_base64": "SECRET_BINARY_DATA", "content_type": "application/pdf",
                        "source_title": "Q1 Report", "source_columns": ["a", "b"],
                        "source_data": [{"a": 1, "b": 2}],
                    },
                    created_by_agent="capability",
                )
                await session.commit()

            projected = await recent_artifact_context(str(conversation_id))
            assert projected is not None
            assert projected["artifact_id"] == str(created.artifact_id)
            assert projected["type"] == "document"
            assert projected["filename"] == "r.pdf"
            assert projected["source_title"] == "Q1 Report"
            assert projected["source_data"] == [{"a": 1, "b": 2}]
            # never leaks the rendered binary into a prompt
            assert "content_base64" not in projected
            assert "SECRET_BINARY_DATA" not in str(projected)
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_table_rows_are_capped(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            rows = [{"i": i} for i in range(25)]
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": ["i"], "rows": rows}, created_by_agent="capability",
                )
                await session.commit()

            projected = await recent_artifact_context(str(conversation_id))
            assert len(projected["rows"]) == 10
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_target_artifact_id_overrides_the_conversations_latest(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                repo = ArtifactRepository(session)
                older = await repo.create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": ["a"], "rows": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as session:
                newer = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="chart",
                    spec={"data": []}, created_by_agent="capability",
                )
                await session.commit()

            # Without an override: the newest one.
            default_projection = await recent_artifact_context(str(conversation_id))
            assert default_projection["artifact_id"] == str(newer.artifact_id)

            # With an explicit override: the named one, even though it's not the latest.
            override_projection = await recent_artifact_context(
                str(conversation_id), target_artifact_id=str(older.artifact_id)
            )
            assert override_projection["artifact_id"] == str(older.artifact_id)
        finally:
            await _delete_artifacts(older.artifact_id, newer.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_unknown_target_artifact_id_degrades_to_none(self):
        _, conversation_id = await _create_conversation()
        try:
            result = await recent_artifact_context(str(conversation_id), target_artifact_id=str(uuid.uuid4()))
            assert result is None
        finally:
            await _delete_conversation(conversation_id)


@pytest.mark.asyncio
class TestRecentArtifactContextDashboard:
    """Living Dashboards — _project()'s dashboard branch. dashboard_artifact()
    (app/graph/nodes/_artifacts.py) stores each composed chart's real spec inline under
    spec["charts"]; these tests mirror that real shape rather than a simplified stand-in."""

    def _dashboard_spec(self, n_charts: int, rows_per_chart: int) -> dict:
        return {
            "layout": "grid",
            "charts": [
                {
                    "chartType": "bar",
                    "data": [{"facility": f"F{i}", "score": i} for i in range(rows_per_chart)],
                    "encoding": {"x": "facility", "y": ["score"]},
                    "source_connector": f"claims.quality_score:{c}",
                }
                for c in range(n_charts)
            ],
            "source_connector": "revenue_integrity.portfolio_report",
        }

    async def test_projects_a_dashboards_real_chart_data(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="dashboard",
                    spec=self._dashboard_spec(n_charts=2, rows_per_chart=3), created_by_agent="capability",
                )
                await session.commit()

            projected = await recent_artifact_context(str(conversation_id))
            assert projected is not None
            assert projected["type"] == "dashboard"
            assert projected["layout"] == "grid"
            assert len(projected["charts"]) == 2
            assert projected["charts"][0]["chartType"] == "bar"
            assert projected["charts"][0]["encoding"] == {"x": "facility", "y": ["score"]}
            assert projected["charts"][0]["data"] == [{"facility": "F0", "score": 0}, {"facility": "F1", "score": 1}, {"facility": "F2", "score": 2}]
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_chart_count_is_capped_at_max_charts(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="dashboard",
                    spec=self._dashboard_spec(n_charts=8, rows_per_chart=1), created_by_agent="capability",
                )
                await session.commit()

            projected = await recent_artifact_context(str(conversation_id))
            assert len(projected["charts"]) == 5  # _MAX_CHARTS
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_each_charts_rows_are_capped(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                created = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="dashboard",
                    spec=self._dashboard_spec(n_charts=1, rows_per_chart=25), created_by_agent="capability",
                )
                await session.commit()

            projected = await recent_artifact_context(str(conversation_id))
            assert len(projected["charts"][0]["data"]) == 10  # _MAX_ROWS
        finally:
            await _delete_artifacts(created.artifact_id)
            await _delete_conversation(conversation_id)

    async def test_target_artifact_id_override_works_for_a_dashboard(self):
        tenant_id, conversation_id = await _create_conversation()
        try:
            async with async_session() as session:
                table = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="table",
                    spec={"columns": ["a"], "rows": []}, created_by_agent="capability",
                )
                await session.commit()

            async with async_session() as session:
                dashboard = await ArtifactRepository(session).create(
                    tenant_id=tenant_id, conversation_id=conversation_id, type="dashboard",
                    spec=self._dashboard_spec(n_charts=1, rows_per_chart=1), created_by_agent="capability",
                )
                await session.commit()

            # Without an override: the latest (the dashboard, created after the table).
            default_projection = await recent_artifact_context(str(conversation_id))
            assert default_projection["type"] == "dashboard"

            # With an explicit override naming the older table instead.
            override_projection = await recent_artifact_context(
                str(conversation_id), target_artifact_id=str(table.artifact_id)
            )
            assert override_projection["type"] == "table"
            assert override_projection["artifact_id"] == str(table.artifact_id)
        finally:
            await _delete_artifacts(table.artifact_id, dashboard.artifact_id)
            await _delete_conversation(conversation_id)
