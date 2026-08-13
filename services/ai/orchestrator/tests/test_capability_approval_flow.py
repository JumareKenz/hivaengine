"""
Real Postgres exercise of PostgresApprovalStore (A.6) — proves the actual `capability_approvals`
table round-trips correctly, not just that the in-memory FakeApprovalStore in test_capability_host.py
behaves right. That file covers CapabilityHost's logic against the Protocol; this file covers the
concrete adapter against a live database, matching test_audit_chain.py's own convention split.
"""

import uuid

import pytest
from sqlalchemy import delete

from app.core.database import async_session
from app.fabric.adapters import PostgresApprovalStore
from app.models.capability_approval import CapabilityApproval


@pytest.fixture
def tenant_id():
    return f"org-{uuid.uuid4()}"


@pytest.fixture(autouse=True)
async def _cleanup(tenant_id):
    yield
    async with async_session() as session:
        await session.execute(delete(CapabilityApproval).where(CapabilityApproval.tenant_id == tenant_id))
        await session.commit()


async def test_create_pending_persists_and_round_trips(tenant_id):
    store = PostgresApprovalStore()
    created = await store.create_pending(
        tenant_id=tenant_id,
        capability_name="test.mutate",
        capability_version="1.0.0",
        payload={"message": "hi"},
        connection_id=None,
        requested_by="user-1",
        correlation_id="corr-1",
    )
    assert created.status == "pending"
    assert created.approval_id

    fetched = await store.get(created.approval_id)
    assert fetched is not None
    assert fetched.tenant_id == tenant_id
    assert fetched.capability_name == "test.mutate"
    assert fetched.payload == {"message": "hi"}
    assert fetched.requested_by == "user-1"


async def test_get_unknown_returns_none(tenant_id):
    store = PostgresApprovalStore()
    assert await store.get("does-not-exist") is None


async def test_decide_approved_then_mark_executed(tenant_id):
    store = PostgresApprovalStore()
    created = await store.create_pending(
        tenant_id=tenant_id, capability_name="test.mutate", capability_version="1.0.0",
        payload={}, connection_id=None, requested_by="user-1", correlation_id=None,
    )

    decided = await store.decide(created.approval_id, approved=True, decided_by="approver-1", reason="ok")
    assert decided.status == "approved"
    assert decided.decided_by == "approver-1"
    assert decided.reason == "ok"
    assert decided.decided_at is not None

    await store.mark_executed(created.approval_id)
    final = await store.get(created.approval_id)
    assert final.status == "executed"


async def test_decide_rejected(tenant_id):
    store = PostgresApprovalStore()
    created = await store.create_pending(
        tenant_id=tenant_id, capability_name="test.mutate", capability_version="1.0.0",
        payload={}, connection_id=None, requested_by="user-1", correlation_id=None,
    )
    decided = await store.decide(created.approval_id, approved=False, decided_by="approver-1", reason="no")
    assert decided.status == "rejected"


async def test_deciding_twice_raises(tenant_id):
    store = PostgresApprovalStore()
    created = await store.create_pending(
        tenant_id=tenant_id, capability_name="test.mutate", capability_version="1.0.0",
        payload={}, connection_id=None, requested_by="user-1", correlation_id=None,
    )
    await store.decide(created.approval_id, approved=True, decided_by="approver-1", reason=None)
    with pytest.raises(ValueError):
        await store.decide(created.approval_id, approved=True, decided_by="approver-1", reason=None)


async def test_mark_executed_requires_approved_status(tenant_id):
    store = PostgresApprovalStore()
    created = await store.create_pending(
        tenant_id=tenant_id, capability_name="test.mutate", capability_version="1.0.0",
        payload={}, connection_id=None, requested_by="user-1", correlation_id=None,
    )
    with pytest.raises(ValueError):
        await store.mark_executed(created.approval_id)  # still pending, never approved
