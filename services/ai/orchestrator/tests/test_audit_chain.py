"""
Real Postgres exercise of AuditRepository — proves the hash chain is genuinely computed and
verifiable (not just structurally present), and that concurrent writers for the same tenant are
correctly serialized by the advisory lock rather than forking the chain. Uses the actual
hiva_orchestrator database (same one app/core/database.py's engine points at), not a mock.
"""

import asyncio
import uuid

import psycopg
import pytest

from app.core.config import settings
from app.core.database import async_session
from app.governance.audit import AuditRepository


@pytest.fixture
def tenant_id():
    return uuid.uuid4()


async def test_chain_links_and_verifies(tenant_id):
    async with async_session() as session:
        repo = AuditRepository(session)
        e1 = await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 1})
        e2 = await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 2})
        e3 = await repo.record(tenant_id, "agent", "research", "tool_call:query_data", details={"n": 3})
        await session.commit()

        assert e1.prev_hash == "genesis"
        assert e2.prev_hash == e1.row_hash
        assert e3.prev_hash == e2.row_hash
        assert len({e1.row_hash, e2.row_hash, e3.row_hash}) == 3  # all distinct

        is_valid, broken_id = await repo.verify_chain(tenant_id)
        assert is_valid is True
        assert broken_id is None


async def test_verify_chain_detects_tampering(tenant_id):
    async with async_session() as session:
        repo = AuditRepository(session)
        e1 = await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 1})
        await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 2})
        await session.commit()

    # Simulate real tampering: direct DB access bypassing the app entirely, as the owner role —
    # the app's own role (hiva_orchestrator_app) is deliberately not granted UPDATE/DELETE on
    # audit_events (see the grants migration), so this is the only way a row could ever change
    # after the fact, and it's exactly what the hash chain exists to make detectable.
    async with await psycopg.AsyncConnection.connect(settings.CHECKPOINTER_SETUP_DSN) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE audit_events SET details = %s WHERE event_id = %s",
                ('{"n": 999}', str(e1.event_id)),
            )
        await conn.commit()

    async with async_session() as session:
        repo = AuditRepository(session)
        is_valid, broken_id = await repo.verify_chain(tenant_id)
        assert is_valid is False
        assert broken_id == str(e1.event_id)


async def test_query_events_filters_by_actor_and_resource_type(tenant_id):
    async with async_session() as session:
        repo = AuditRepository(session)
        await repo.record(tenant_id, "agent", "actor-a", "tool_call:query_data", resource_type="claim")
        await repo.record(tenant_id, "agent", "actor-b", "tool_call:query_data", resource_type="claim")
        await repo.record(tenant_id, "agent", "actor-a", "tool_call:query_data", resource_type="note")
        await session.commit()

        by_actor = await repo.query_events(tenant_id, actor_id="actor-a")
        assert {e.resource_type for e in by_actor} == {"claim", "note"}

        by_resource = await repo.query_events(tenant_id, resource_type="claim")
        assert {e.actor_id for e in by_resource} == {"actor-a", "actor-b"}


async def test_query_events_orders_most_recent_first_and_respects_limit(tenant_id):
    async with async_session() as session:
        repo = AuditRepository(session)
        e1 = await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 1})
        e2 = await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 2})
        e3 = await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": 3})
        await session.commit()

        events = await repo.query_events(tenant_id, limit=2)
        assert [e.event_id for e in events] == [e3.event_id, e2.event_id]
        assert e1.event_id not in [e.event_id for e in events]


async def test_query_events_scoped_to_tenant_never_leaks_another_tenants_rows(tenant_id):
    other_tenant_id = uuid.uuid4()
    async with async_session() as session:
        repo = AuditRepository(session)
        await repo.record(tenant_id, "agent", "data", "tool_call:query_data")
        await repo.record(other_tenant_id, "agent", "data", "tool_call:query_data")
        await repo.record(other_tenant_id, "agent", "data", "tool_call:query_data")
        await session.commit()

        mine = await repo.query_events(tenant_id)
        theirs = await repo.query_events(other_tenant_id)
        assert len(mine) == 1
        assert len(theirs) == 2


async def test_concurrent_writes_for_same_tenant_do_not_fork_the_chain(tenant_id):
    async def write_one(n: int):
        async with async_session() as session:
            repo = AuditRepository(session)
            await repo.record(tenant_id, "agent", "data", "tool_call:query_data", details={"n": n})
            await session.commit()

    await asyncio.gather(*(write_one(i) for i in range(10)))

    async with async_session() as session:
        repo = AuditRepository(session)
        is_valid, broken_id = await repo.verify_chain(tenant_id)
        assert is_valid is True
        assert broken_id is None

        from sqlalchemy import select

        from app.models.audit import AuditEvent

        result = await session.execute(select(AuditEvent).where(AuditEvent.tenant_id == tenant_id))
        rows = result.scalars().all()
        assert len(rows) == 10
        assert len({r.row_hash for r in rows}) == 10  # no two writers produced the same hash
