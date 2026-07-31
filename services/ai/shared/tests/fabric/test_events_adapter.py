"""
Event publisher tests.

The JetStream tests run against a **real NATS server** and subscribe to read the messages back,
because the only claim worth making about an event bus is that a subscriber actually receives what
was published. A mocked client would verify that a method was called, which is not the same thing at
all — it would pass just as happily with a broken subject scheme or an unserializable payload.

They skip (never silently pass) when no broker is reachable, so the suite stays runnable in an
environment without one:

    docker run -d --rm -p 14222:4222 nats:2.10-alpine -js
"""

import asyncio
import json
import logging
import os

import pytest
import pytest_asyncio

from shared.fabric.adapters import JetStreamEventPublisher, LoggingEventPublisher, NullEventPublisher
from shared.fabric.ports import EventPublisher, EventType, PlatformEvent

NATS_URL = os.getenv("HIVA_TEST_NATS_URL", "nats://127.0.0.1:14222")
TEST_STREAM = "HIVA_EVENTS_TEST"


class TestNullPublisher:
    @pytest.mark.asyncio
    async def test_drops_silently_so_the_surface_works_without_a_broker(self):
        publisher = NullEventPublisher()

        assert await publisher.publish(PlatformEvent(type="x", tenant_id="t")) is None
        assert isinstance(publisher, EventPublisher)


class TestLoggingPublisher:
    @pytest.mark.asyncio
    async def test_writes_the_event_and_its_subject(self, caplog):
        with caplog.at_level(logging.INFO, logger="hiva.fabric.events"):
            await LoggingEventPublisher().publish(
                PlatformEvent(type=EventType.CAPABILITY_COMPLETED, tenant_id="t1")
            )

        assert "hiva.events.capability.completed.t1" in caplog.text


class TestUnreachableBroker:
    """The port's central rule: publishing must never raise. A broker outage must not turn a
    successful capability invocation into a failed one."""

    @pytest.fixture
    def publisher(self) -> JetStreamEventPublisher:
        return JetStreamEventPublisher("nats://127.0.0.1:1", connect_timeout=0.2)

    @pytest.mark.asyncio
    async def test_publish_does_not_raise_when_the_broker_is_down(self, publisher):
        await publisher.publish(PlatformEvent(type="x", tenant_id="t"))  # must not raise

    @pytest.mark.asyncio
    async def test_connect_reports_failure_rather_than_raising(self, publisher):
        assert await publisher.connect() is False

    @pytest.mark.asyncio
    async def test_repeated_drops_are_logged_once_at_warning_then_demoted(self, publisher, caplog):
        """A broker down for an hour would otherwise emit one warning per invocation and bury
        everything else in the log."""
        with caplog.at_level(logging.WARNING, logger="hiva.fabric.events"):
            for _ in range(5):
                await publisher.publish(PlatformEvent(type="x", tenant_id="t"))

        assert caplog.text.count("dropping events") == 1


@pytest_asyncio.fixture
async def jetstream(request):
    """A connected publisher against an emptied test stream.

    Purging per test is not fastidiousness — it is required for correctness. JetStream *persists*,
    which is the entire reason it was chosen over core NATS, so without it a new pull subscription
    replays every message earlier tests published and assertions start matching the wrong events.
    That is exactly how this suite first failed.
    """
    publisher = JetStreamEventPublisher(NATS_URL, stream_name=TEST_STREAM, connect_timeout=1.0)
    if not await publisher.connect():
        # Two distinct causes look identical from here, so name both: no broker running, or another
        # stream on this broker already claims `hiva.events.>` (NATS refuses overlapping subjects,
        # and connect() creates the stream). The second happens after an ad hoc run that left a
        # differently-named stream behind — `nats stream ls` / delete it, or use a clean broker.
        pytest.skip(
            f"No usable NATS at {NATS_URL}: either nothing is listening, or an existing stream "
            f"already claims hiva.events.> and blocks creating {TEST_STREAM}."
        )

    # Purge rather than create-a-unique-stream-per-test: NATS refuses two streams whose subjects
    # overlap, and every event's subject is derived from its type and tenant (`hiva.events.>`), so
    # per-test streams would all claim the same subject space and the second one would fail with
    # "subjects overlap with an existing stream". Purging gives the same isolation without that.
    await publisher._js.purge_stream(TEST_STREAM)

    yield publisher, TEST_STREAM

    await publisher.close()


@pytest.mark.asyncio
class TestRealJetStream:
    async def _subscribe(self, stream_name: str, subject: str):
        """A durable-free pull subscription bound to this test's stream, used to read back what was
        actually delivered."""
        import nats

        nc = await nats.connect(NATS_URL)
        js = nc.jetstream()
        sub = await js.pull_subscribe(subject, durable=None, stream=stream_name)
        return nc, sub

    async def test_a_published_event_is_actually_received(self, jetstream):
        """The claim that matters. Publish, then read it back off the stream."""
        publisher, stream = jetstream
        nc, sub = await self._subscribe(stream, "hiva.events.capability.completed.*")
        try:
            event = PlatformEvent(
                type=EventType.CAPABILITY_COMPLETED,
                tenant_id="tenant-real",
                capability="data.query",
                capability_version="1.0.0",
                correlation_id="corr-1",
                payload={"row_count": 3},
            )
            await publisher.publish(event)

            messages = await sub.fetch(1, timeout=5)
            received = json.loads(messages[0].data)
            await messages[0].ack()
        finally:
            await nc.close()

        assert received["event_id"] == event.event_id
        assert received["capability"] == "data.query"
        assert received["correlation_id"] == "corr-1"
        assert received["payload"] == {"row_count": 3}

    async def test_subject_hierarchy_supports_a_platform_wide_subscription(self, jetstream):
        """`hiva.events.capability.>` must catch every capability event across every tenant — the
        design reason the tenant goes last in the subject."""
        publisher, stream = jetstream
        nc, sub = await self._subscribe(stream, "hiva.events.capability.>")
        try:
            for tenant in ("tenant-a", "tenant-b"):
                await publisher.publish(
                    PlatformEvent(type=EventType.CAPABILITY_INVOKED, tenant_id=tenant)
                )

            messages = await sub.fetch(2, timeout=5)
            tenants = sorted(json.loads(m.data)["tenant_id"] for m in messages)
            for message in messages:
                await message.ack()
        finally:
            await nc.close()

        assert tenants == ["tenant-a", "tenant-b"]

    async def test_events_persist_for_a_subscriber_that_was_not_yet_listening(self, jetstream):
        """The reason for JetStream over core NATS: core NATS is fire-and-forget, so a subscriber
        that was down when an event was published would never learn it happened."""
        publisher, stream = jetstream
        event = PlatformEvent(
            type=EventType.CAPABILITY_FAILED, tenant_id="tenant-late", payload={"reason": "upstream 503"}
        )
        await publisher.publish(event)

        await asyncio.sleep(0.1)
        nc, sub = await self._subscribe(stream, "hiva.events.capability.failed.tenant-late")
        try:
            messages = await sub.fetch(1, timeout=5)
            received = json.loads(messages[0].data)
            await messages[0].ack()
        finally:
            await nc.close()

        assert received["payload"]["reason"] == "upstream 503"

    async def test_stream_setup_is_idempotent(self, jetstream):
        """Called on every connect, so a fresh environment needs no manual provisioning step."""
        publisher, _ = jetstream
        assert await publisher.connect() is True
        await publisher._ensure_stream()
        await publisher._ensure_stream()

    async def test_a_custom_domain_event_type_flows_through_unchanged(self, jetstream):
        """A capability must be able to emit an event type the platform never declared, without
        editing ports/events.py."""
        publisher, stream = jetstream
        nc, sub = await self._subscribe(stream, "hiva.events.forecast.>")
        try:
            await publisher.publish(
                PlatformEvent(type="forecast.model_retrained", tenant_id="t9", payload={"rmse": 0.21})
            )
            messages = await sub.fetch(1, timeout=5)
            received = json.loads(messages[0].data)
            await messages[0].ack()
        finally:
            await nc.close()

        assert received["type"] == "forecast.model_retrained"
        assert received["payload"]["rmse"] == 0.21
