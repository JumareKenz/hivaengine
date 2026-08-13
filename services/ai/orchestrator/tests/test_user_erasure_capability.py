"""
Real Postgres, real CapabilityHost, real ApprovalStore exercise of `data.erase_user` (ADR-013) —
proves the full erasure path across conversations/messages/memories/checkpointer state AND the
audit-chain tombstone, in one live run: a second, unrelated user's rows in the SAME tenant survive
untouched, and `verify_chain()` still validates the tenant's audit trail after tombstoning.
"""

import uuid

import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session
from app.fabric.adapters import PostgresApprovalStore, PostgresAuditSink
from app.fabric.host import CapabilityHost
from app.fabric.user_erasure import EraseUserCapability
from app.governance.audit import AuditRepository
from app.models.capability_approval import CapabilityApproval
from app.models.conversation import Conversation, Message
from app.models.memory import Memory
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.contracts import ApprovalRequired, CapabilityContext, CapabilityRequest, PermissionDenied
from shared.fabric.registry import CapabilityRegistry


@pytest.fixture
async def tenant():
    org_id = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        await session.commit()
        tenant_id = tenant.tenant_id

    yield org_id, tenant_id

    async with async_session() as session:
        await session.execute(delete(CapabilityApproval).where(CapabilityApproval.tenant_id == org_id))
        await session.execute(text("DELETE FROM checkpoint_writes WHERE thread_id LIKE :p"), {"p": f"{tenant_id}%"})
        await session.execute(text("DELETE FROM checkpoint_blobs WHERE thread_id LIKE :p"), {"p": f"{tenant_id}%"})
        await session.execute(text("DELETE FROM checkpoints WHERE thread_id LIKE :p"), {"p": f"{tenant_id}%"})
        await session.execute(delete(Message).where(Message.conversation_id.in_(
            text("SELECT conversation_id FROM conversations WHERE tenant_id = :t").bindparams(t=tenant_id)
        )))
        await session.execute(delete(Conversation).where(Conversation.tenant_id == tenant_id))
        await session.execute(delete(Memory).where(Memory.tenant_id == tenant_id))
        # audit_events is append-only by DB grant (hiva_orchestrator_app has no DELETE) — same
        # reason test_audit_chain.py never cleans it up either. Test rows are harmless, scoped to
        # a random per-test tenant_id, and never queried by other tests.
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        await session.commit()


def _build_host(session: AsyncSession) -> CapabilityHost:
    registry = CapabilityRegistry()
    registry.register(EraseUserCapability())
    return CapabilityHost(
        registry=registry,
        audit_sink=PostgresAuditSink(session),
        events=NullEventPublisher(),
        approvals=PostgresApprovalStore(),
    )


async def _seed_user_data(session: AsyncSession, tenant_id: uuid.UUID, user_id: str, turn_id: str) -> uuid.UUID:
    conv = Conversation(tenant_id=tenant_id, user_id=user_id, title="test conversation")
    session.add(conv)
    await session.flush()

    session.add(Message(conversation_id=conv.conversation_id, role="user", content={"text": "hello"}))
    session.add(
        Message(
            conversation_id=conv.conversation_id,
            role="assistant",
            content={"text": "hi there", "turn_id": turn_id},
        )
    )
    session.add(Memory(tenant_id=tenant_id, user_id=user_id, summary="remembered fact", kind="analysis"))
    await session.flush()

    await session.execute(
        text(
            "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint) "
            "VALUES (:tid, '', 'ckpt-1', '{}'::jsonb)"
        ),
        {"tid": turn_id},
    )
    await session.execute(
        text(
            "INSERT INTO checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type) "
            "VALUES (:tid, '', 'chan', 'v1', 'json')"
        ),
        {"tid": turn_id},
    )
    await session.execute(
        text(
            "INSERT INTO checkpoint_writes (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, blob) "
            "VALUES (:tid, '', 'ckpt-1', 'task-1', 0, 'chan', ''::bytea)"
        ),
        {"tid": turn_id},
    )
    return conv.conversation_id


async def _checkpoint_row_counts(session: AsyncSession, thread_id: str) -> tuple[int, int, int]:
    c = (await session.execute(text("SELECT count(*) FROM checkpoints WHERE thread_id = :t"), {"t": thread_id})).scalar()
    b = (await session.execute(text("SELECT count(*) FROM checkpoint_blobs WHERE thread_id = :t"), {"t": thread_id})).scalar()
    w = (await session.execute(text("SELECT count(*) FROM checkpoint_writes WHERE thread_id = :t"), {"t": thread_id})).scalar()
    return c, b, w


async def test_erase_user_removes_target_and_preserves_unrelated_user(tenant):
    org_id, tenant_id = tenant
    target_user = "target-user"
    other_user = "other-user"
    target_turn = f"{tenant_id}-turn-target"
    other_turn = f"{tenant_id}-turn-other"

    async with async_session() as session:
        await _seed_user_data(session, tenant_id, target_user, target_turn)
        await _seed_user_data(session, tenant_id, other_user, other_turn)
        # A capability invocation for BOTH users, to give the audit trail real actor_id rows.
        repo = AuditRepository(session)
        await repo.record(tenant_id, "user", target_user, "capability.invoked", details={"n": 1})
        await repo.record(tenant_id, "user", other_user, "capability.invoked", details={"n": 2})
        await session.commit()

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.erase_user",
                CapabilityRequest(payload={"user_id": target_user, "reason": "data subject request"}),
                ctx,
            )
        approval_id = exc.value.details["approval_id"]

        await host.decide_approval(approval_id, ctx, approved=True, reason="verified request")
        result = await host.execute_approved(approval_id, ctx)

        assert result.success is True
        assert result.output["conversations_deleted"] == 1
        assert result.output["messages_deleted"] == 2
        assert result.output["memories_deleted"] == 1
        assert result.output["checkpoint_threads_deleted"] == 1
        assert result.output["audit_events_tombstoned"] >= 1

    async with async_session() as session:
        target_convs = (
            await session.execute(text("SELECT count(*) FROM conversations WHERE tenant_id = :t AND user_id = :u"), {"t": str(tenant_id), "u": target_user})
        ).scalar()
        assert target_convs == 0

        other_convs = (
            await session.execute(text("SELECT count(*) FROM conversations WHERE tenant_id = :t AND user_id = :u"), {"t": str(tenant_id), "u": other_user})
        ).scalar()
        assert other_convs == 1

        target_memories = (
            await session.execute(text("SELECT count(*) FROM memories WHERE tenant_id = :t AND user_id = :u"), {"t": str(tenant_id), "u": target_user})
        ).scalar()
        assert target_memories == 0

        other_memories = (
            await session.execute(text("SELECT count(*) FROM memories WHERE tenant_id = :t AND user_id = :u"), {"t": str(tenant_id), "u": other_user})
        ).scalar()
        assert other_memories == 1

        target_c, target_b, target_w = await _checkpoint_row_counts(session, target_turn)
        assert (target_c, target_b, target_w) == (0, 0, 0)

        other_c, other_b, other_w = await _checkpoint_row_counts(session, other_turn)
        assert (other_c, other_b, other_w) == (1, 1, 1)

        # Audit chain still verifies after tombstoning.
        repo = AuditRepository(session)
        is_valid, broken_id = await repo.verify_chain(tenant_id)
        assert is_valid is True, f"chain broken at {broken_id}"

        events = await repo.query_events(tenant_id, limit=50)
        target_rows = [e for e in events if e.details == {"_erased": True}]
        assert target_rows, "expected at least one tombstoned row"
        assert all(e.actor_id == "[erased]" for e in target_rows)

        other_rows = [e for e in events if e.actor_id == other_user]
        assert other_rows, "expected the other user's audit rows to survive untouched"


async def test_org_viewer_cannot_invoke(tenant):
    org_id, _ = tenant
    async with async_session() as session:
        host = _build_host(session)
        viewer_ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])

        with pytest.raises(PermissionDenied):
            await host.invoke(
                "data.erase_user",
                CapabilityRequest(payload={"user_id": "someone", "reason": "x"}),
                viewer_ctx,
            )


async def test_erase_user_with_no_data_is_a_safe_no_op(tenant):
    org_id, tenant_id = tenant
    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.erase_user",
                CapabilityRequest(payload={"user_id": "never-existed", "reason": "data subject request"}),
                ctx,
            )
        approval_id = exc.value.details["approval_id"]
        await host.decide_approval(approval_id, ctx, approved=True, reason="ok")
        result = await host.execute_approved(approval_id, ctx)

        assert result.success is True
        assert result.output["conversations_deleted"] == 0
        assert result.output["audit_events_tombstoned"] == 0
