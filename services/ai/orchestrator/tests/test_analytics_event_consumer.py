"""
`scripts/analytics_event_consumer.py` — the Event Bus's first real subscriber. Loaded by file path
since scripts/ is a standalone tool directory, not an importable package (matches
tests/test_replay_evaluation.py's own precedent for testing a script this way).

The durable-consumer/no-double-consumption tests run against the REAL NATS JetStream broker this
environment already runs (confirmed reachable throughout this session) — not mocked, since the
entire point of this increment is that a real broker and a real stream already exist.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import importlib.util
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

_SPEC = importlib.util.spec_from_file_location(
    "analytics_event_consumer", Path(__file__).resolve().parents[1] / "scripts" / "analytics_event_consumer.py"
)
analytics_event_consumer = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(analytics_event_consumer)

_insert_activity_row = analytics_event_consumer._insert_activity_row
run = analytics_event_consumer.run

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
NATS_URL = "nats://127.0.0.1:4222"


def _event(**overrides) -> dict:
    base = {
        "type": "capability.completed",
        "tenant_id": ORG_ID,
        "event_id": str(uuid.uuid4()),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "correlation_id": str(uuid.uuid4()),
        "capability": "claims.validate",
        "capability_version": "0.1.0",
        "actor_id": "test-actor",
    }
    base.update(overrides)
    return base


async def _count_rows_for_correlation(correlation_id: str) -> int:
    from app.core.database import async_session
    from app.models.activity_event import ActivityEvent

    async with async_session() as session:
        rows = (
            await session.execute(select(ActivityEvent).where(ActivityEvent.correlation_id == correlation_id))
        ).scalars().all()
        return len(rows)


@pytest.mark.asyncio
class TestInsertActivityRow:
    async def test_resolvable_tenant_creates_a_real_row(self):
        event = _event()
        await _insert_activity_row(event)
        try:
            count = await _count_rows_for_correlation(event["correlation_id"])
            assert count == 1
        finally:
            await _delete_by_correlation(event["correlation_id"])

    async def test_unresolvable_tenant_is_skipped_without_crashing(self):
        event = _event(tenant_id="org-that-does-not-exist-xyz")
        await _insert_activity_row(event)  # must not raise
        count = await _count_rows_for_correlation(event["correlation_id"])
        assert count == 0


async def _delete_by_correlation(correlation_id: str) -> None:
    from app.core.database import async_session
    from app.models.activity_event import ActivityEvent

    async with async_session() as session:
        rows = (
            await session.execute(select(ActivityEvent).where(ActivityEvent.correlation_id == correlation_id))
        ).scalars().all()
        for row in rows:
            await session.delete(row)
        await session.commit()


@pytest.mark.asyncio
class TestDurableConsumerAgainstTheRealBroker:
    """Proves the actual pipeline end to end against the real, already-running NATS JetStream
    broker — publish -> stream -> durable pull consumer -> DB row — and that the durable ack
    genuinely prevents reprocessing on a second run, not just in theory."""

    async def test_publish_then_consume_creates_exactly_one_row_and_a_second_run_creates_none(self):
        import json

        import nats

        correlation_id = str(uuid.uuid4())
        event = _event(correlation_id=correlation_id)

        nc = await nats.connect(servers=[NATS_URL], connect_timeout=5)
        try:
            js = nc.jetstream()
            subject = f"hiva.events.{event['type']}.{event['tenant_id']}"
            await js.publish(subject, json.dumps(event).encode())
        finally:
            await nc.close()

        try:
            # First run: the real event we just published should be fetched and stored.
            await run(NATS_URL, max_events=50)
            first_count = await _count_rows_for_correlation(correlation_id)
            assert first_count == 1

            # Second run: the durable consumer already acked it — must not reprocess.
            await run(NATS_URL, max_events=50)
            second_count = await _count_rows_for_correlation(correlation_id)
            assert second_count == 1
        finally:
            await _delete_by_correlation(correlation_id)
