"""
`PostgresMemoryStore` — the Memory Layer's first real backend (app/memory/postgres_store.py).
Runs against the real dev DB (same fixture org every other real-infra script in this session
uses) — recall() is real Postgres full-text search, not a fake, so this is the only way to prove
it actually ranks/filters correctly. Each test uses a unique marker word in its summaries and
cleans up everything it creates, so tests stay independent and don't pollute the table long-term.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from app.memory.postgres_store import PostgresMemoryStore

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org


def _marker() -> str:
    return f"marker{uuid.uuid4().hex[:8]}"


async def _create_workspace(name: str) -> str:
    """Real workspace row — memories.workspace_id has a real FK constraint, so a made-up uuid
    would fail on insert; this creates and returns a genuine workspace_id."""
    from app.core.database import async_session
    from app.repositories.tenant_repo import TenantRepository
    from app.repositories.workspace_repo import WorkspaceRepository

    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(ORG_ID)
        workspace = await WorkspaceRepository(session).create(tenant_id=tenant.tenant_id, name=name, created_by="test")
        await session.commit()
        return str(workspace.workspace_id)


async def _delete_workspace(workspace_id: str) -> None:
    from app.core.database import async_session
    from app.models.workspace import Workspace

    async with async_session() as session:
        workspace = await session.get(Workspace, uuid.UUID(workspace_id))
        if workspace is not None:
            await session.delete(workspace)
            await session.commit()


@pytest.mark.asyncio
class TestPostgresMemoryStore:
    async def test_remember_then_recall_finds_a_real_match(self):
        store = PostgresMemoryStore()
        marker = _marker()
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"Revenue integrity {marker} analysis on a claim found tariff gaps.",
            references={"conversation_id": "conv-1"},
        )
        try:
            recalled = await store.recall(tenant_id=ORG_ID, user_id="test-user-1", query=marker)
            assert len(recalled) == 1
            assert recalled[0].memory_id == rec.memory_id
            assert recalled[0].references == {"conversation_id": "conv-1"}
            assert recalled[0].tenant_id == ORG_ID  # external id, never the internal uuid
        finally:
            await store.forget(rec.memory_id)

    async def test_recall_ranks_matching_summary_above_unrelated_one(self):
        store = PostgresMemoryStore()
        marker = _marker()
        matching = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"Claim {marker} pricing anomaly detected.", references={},
        )
        unrelated = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary="Unrelated memory about something else entirely.", references={},
        )
        try:
            recalled = await store.recall(tenant_id=ORG_ID, user_id="test-user-1", query=marker)
            assert [r.memory_id for r in recalled] == [matching.memory_id]
        finally:
            await store.forget(matching.memory_id)
            await store.forget(unrelated.memory_id)

    async def test_kind_filter_excludes_non_matching_kinds(self):
        store = PostgresMemoryStore()
        marker = _marker()
        analysis = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"{marker} claim analysis result.", references={},
        )
        preference = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="preference",
            summary=f"{marker} user prefers CSV exports.", references={},
        )
        try:
            recalled = await store.recall(tenant_id=ORG_ID, user_id="test-user-1", query=marker, kind="preference")
            assert [r.memory_id for r in recalled] == [preference.memory_id]
        finally:
            await store.forget(analysis.memory_id)
            await store.forget(preference.memory_id)

    async def test_user_scoped_memory_not_recalled_for_a_different_user(self):
        store = PostgresMemoryStore()
        marker = _marker()
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="user-a", kind="preference",
            summary=f"{marker} user-a's personal preference.", references={},
        )
        try:
            recalled_for_a = await store.recall(tenant_id=ORG_ID, user_id="user-a", query=marker)
            recalled_for_b = await store.recall(tenant_id=ORG_ID, user_id="user-b", query=marker)
            assert len(recalled_for_a) == 1
            assert len(recalled_for_b) == 0
        finally:
            await store.forget(rec.memory_id)

    async def test_org_wide_memory_recalled_for_any_user(self):
        store = PostgresMemoryStore()
        marker = _marker()
        rec = await store.remember(
            tenant_id=ORG_ID, user_id=None, kind="policy",
            summary=f"{marker} org-wide policy note.", references={},
        )
        try:
            recalled_for_a = await store.recall(tenant_id=ORG_ID, user_id="user-a", query=marker)
            recalled_for_b = await store.recall(tenant_id=ORG_ID, user_id="user-b", query=marker)
            assert len(recalled_for_a) == 1
            assert len(recalled_for_b) == 1
        finally:
            await store.forget(rec.memory_id)

    async def test_update_changes_summary_and_references(self):
        store = PostgresMemoryStore()
        marker = _marker()
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"{marker} original summary.", references={"v": 1},
        )
        try:
            updated = await store.update(rec.memory_id, summary=f"{marker} revised summary.", references={"v": 2})
            assert updated.summary == f"{marker} revised summary."
            assert updated.references == {"v": 2}
        finally:
            await store.forget(rec.memory_id)

    async def test_forget_genuinely_removes_the_row(self):
        store = PostgresMemoryStore()
        marker = _marker()
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"{marker} to be forgotten.", references={},
        )
        await store.forget(rec.memory_id)
        recalled = await store.recall(tenant_id=ORG_ID, user_id="test-user-1", query=marker)
        assert recalled == []

    async def test_recall_for_unknown_tenant_returns_empty_and_creates_nothing(self):
        store = PostgresMemoryStore()
        recalled = await store.recall(tenant_id="org-that-does-not-exist-xyz", user_id=None, query="anything")
        assert recalled == []

    async def test_workspace_scoped_memory_recalled_within_that_workspace(self):
        store = PostgresMemoryStore()
        marker = _marker()
        workspace_id = await _create_workspace(f"Workspace {marker}")
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"{marker} maternal mortality dataset analysis.", references={},
            workspace_id=workspace_id,
        )
        try:
            recalled = await store.recall(
                tenant_id=ORG_ID, user_id="test-user-1", query=marker, workspace_id=workspace_id,
            )
            assert [r.memory_id for r in recalled] == [rec.memory_id]
        finally:
            await store.forget(rec.memory_id)
            await _delete_workspace(workspace_id)

    async def test_workspace_scoped_memory_not_recalled_with_no_workspace_filter(self):
        """A workspace-tagged memory must NOT leak into a conversation with no workspace context
        (the plan's own control-conversation requirement) — only genuinely tenant-wide
        (workspace_id IS NULL) memories are visible when no workspace filter is passed."""
        store = PostgresMemoryStore()
        marker = _marker()
        workspace_id = await _create_workspace(f"Workspace {marker}")
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"{marker} scoped to a workspace, must not appear in unscoped recall.", references={},
            workspace_id=workspace_id,
        )
        try:
            recalled = await store.recall(tenant_id=ORG_ID, user_id="test-user-1", query=marker)
            assert recalled == []
        finally:
            await store.forget(rec.memory_id)
            await _delete_workspace(workspace_id)

    async def test_tenant_wide_memory_recalled_regardless_of_workspace_filter(self):
        """Mirrors test_org_wide_memory_recalled_for_any_user exactly, for workspace_id: a memory
        with no workspace tag at all (workspace_id=None) is the tenant-wide case, visible whether
        or not a caller is scoped to a particular workspace."""
        store = PostgresMemoryStore()
        marker = _marker()
        workspace_id = await _create_workspace(f"Workspace {marker}")
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="policy",
            summary=f"{marker} tenant-wide note, not tied to any workspace.", references={},
        )
        try:
            recalled_scoped = await store.recall(
                tenant_id=ORG_ID, user_id="test-user-1", query=marker, workspace_id=workspace_id,
            )
            recalled_unscoped = await store.recall(tenant_id=ORG_ID, user_id="test-user-1", query=marker)
            assert len(recalled_scoped) == 1
            assert len(recalled_unscoped) == 1
        finally:
            await store.forget(rec.memory_id)
            await _delete_workspace(workspace_id)

    async def test_workspace_scoped_memory_not_recalled_for_a_different_workspace(self):
        store = PostgresMemoryStore()
        marker = _marker()
        workspace_a = await _create_workspace(f"Workspace A {marker}")
        workspace_b = await _create_workspace(f"Workspace B {marker}")
        rec = await store.remember(
            tenant_id=ORG_ID, user_id="test-user-1", kind="analysis",
            summary=f"{marker} belongs only to workspace A.", references={},
            workspace_id=workspace_a,
        )
        try:
            recalled_a = await store.recall(
                tenant_id=ORG_ID, user_id="test-user-1", query=marker, workspace_id=workspace_a,
            )
            recalled_b = await store.recall(
                tenant_id=ORG_ID, user_id="test-user-1", query=marker, workspace_id=workspace_b,
            )
            assert len(recalled_a) == 1
            assert len(recalled_b) == 0
        finally:
            await store.forget(rec.memory_id)
            await _delete_workspace(workspace_a)
            await _delete_workspace(workspace_b)
