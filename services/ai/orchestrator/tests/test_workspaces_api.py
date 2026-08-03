"""
Route-level tests for app/api/v2/workspaces.py and CreateConversationRequest.workspace_id
(app/api/v2/conversations.py) — runs against the real dev DB, same posture as test_memory_store.py,
since these routes go straight through TenantRepository/WorkspaceRepository/ConversationRepository
with no DB-free fake available (unlike test_workflow_api.py's registry-only routes). Each test
creates its own tenant/workspace/conversation rows and cleans them up.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest
from fastapi import HTTPException

from app.api.v2.conversations import CreateConversationRequest, create_conversation
from app.api.v2.workspaces import CreateWorkspaceRequest, create_workspace, list_workspace_artifacts, list_workspaces
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.repositories.conversation_repo import ConversationRepository
from app.repositories.tenant_repo import TenantRepository
from app.repositories.workspace_repo import WorkspaceRepository

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
OTHER_ORG_ID = "workspace-api-test-other-org"  # a distinct tenant, created on demand by these tests


def _user(tenant_id: str = ORG_ID) -> UserContext:
    return UserContext(user_id="test-user-1", tenant_id=tenant_id, roles=["org_admin"])


async def _delete_workspace(workspace_id: str) -> None:
    from app.models.workspace import Workspace

    async with async_session() as session:
        workspace = await session.get(Workspace, uuid.UUID(workspace_id))
        if workspace is not None:
            await session.delete(workspace)
            await session.commit()


async def _delete_conversation(conversation_id: str) -> None:
    async with async_session() as session:
        conversation = await ConversationRepository(session).get(uuid.UUID(conversation_id))
        if conversation is not None:
            await session.delete(conversation)
            await session.commit()


@pytest.mark.asyncio
class TestCreateAndListWorkspaces:
    async def test_create_then_list_returns_the_new_workspace(self):
        async with async_session() as db:
            created = await create_workspace(CreateWorkspaceRequest(name="Maternal Mortality Project"), user=_user(), db=db)
        try:
            assert created.name == "Maternal Mortality Project"
            assert created.created_by == "test-user-1"
            async with async_session() as db:
                listed = await list_workspaces(user=_user(), db=db)
            assert created.workspace_id in [w.workspace_id for w in listed]
        finally:
            await _delete_workspace(created.workspace_id)

    async def test_list_for_a_tenant_with_no_bridge_row_returns_empty(self):
        async with async_session() as db:
            listed = await list_workspaces(user=_user("org-with-no-tenant-row-xyz"), db=db)
        assert listed == []


@pytest.mark.asyncio
class TestConversationWorkspaceMembership:
    async def test_conversation_created_inside_a_workspace_is_tagged_with_it(self):
        async with async_session() as db:
            workspace = await create_workspace(CreateWorkspaceRequest(name="Test WS"), user=_user(), db=db)
        try:
            async with async_session() as db:
                response = await create_conversation(
                    CreateConversationRequest(workspace_id=workspace.workspace_id), user=_user(), db=db
                )
            try:
                async with async_session() as db:
                    conversation = await ConversationRepository(db).get(uuid.UUID(response.conversation_id))
                assert str(conversation.workspace_id) == workspace.workspace_id
            finally:
                await _delete_conversation(response.conversation_id)
        finally:
            await _delete_workspace(workspace.workspace_id)

    async def test_conversation_with_no_workspace_id_is_unscoped(self):
        async with async_session() as db:
            response = await create_conversation(CreateConversationRequest(), user=_user(), db=db)
        try:
            async with async_session() as db:
                conversation = await ConversationRepository(db).get(uuid.UUID(response.conversation_id))
            assert conversation.workspace_id is None
        finally:
            await _delete_conversation(response.conversation_id)

    async def test_a_workspace_from_a_different_tenant_is_rejected_with_404(self):
        async with async_session() as db:
            other_tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(OTHER_ORG_ID)
            other_workspace = await WorkspaceRepository(db).create(
                tenant_id=other_tenant.tenant_id, name="Someone else's workspace", created_by="other-user"
            )
            await db.commit()
            other_workspace_id = str(other_workspace.workspace_id)
        try:
            async with async_session() as db:
                with pytest.raises(HTTPException) as exc_info:
                    await create_conversation(
                        CreateConversationRequest(workspace_id=other_workspace_id), user=_user(ORG_ID), db=db
                    )
            assert exc_info.value.status_code == 404
        finally:
            await _delete_workspace(other_workspace_id)

    async def test_a_workspace_id_that_does_not_exist_is_rejected_with_404(self):
        async with async_session() as db:
            with pytest.raises(HTTPException) as exc_info:
                await create_conversation(
                    CreateConversationRequest(workspace_id=str(uuid.uuid4())), user=_user(), db=db
                )
        assert exc_info.value.status_code == 404


@pytest.mark.asyncio
class TestWorkspaceArtifacts:
    async def test_listing_artifacts_for_an_unowned_workspace_is_404(self):
        async with async_session() as db:
            other_tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(OTHER_ORG_ID)
            other_workspace = await WorkspaceRepository(db).create(
                tenant_id=other_tenant.tenant_id, name="Not yours", created_by="other-user"
            )
            await db.commit()
            other_workspace_id = other_workspace.workspace_id
        try:
            async with async_session() as db:
                with pytest.raises(HTTPException) as exc_info:
                    await list_workspace_artifacts(other_workspace_id, user=_user(ORG_ID), db=db)
            assert exc_info.value.status_code == 404
        finally:
            await _delete_workspace(str(other_workspace_id))

    async def test_listing_artifacts_for_a_workspace_with_none_yet_is_an_empty_list(self):
        async with async_session() as db:
            workspace = await create_workspace(CreateWorkspaceRequest(name="Empty WS"), user=_user(), db=db)
        try:
            async with async_session() as db:
                artifacts = await list_workspace_artifacts(uuid.UUID(workspace.workspace_id), user=_user(), db=db)
            assert artifacts == []
        finally:
            await _delete_workspace(workspace.workspace_id)
