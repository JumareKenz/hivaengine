"""
Event Bus: the platform's first real subscriber. `app/fabric/host.py` has published real
`capability.invoked`/`capability.completed`/`capability.failed` events on every real capability
call since [[phase2-claims-intelligence]] — this is the first thing that ever consumes them.

Connects to the real, already-running NATS JetStream broker (no throwaway broker, no mock),
creates a **durable** pull consumer on the `HIVA_EVENTS` stream filtered to
`hiva.events.capability.>`, and for each event inserts one row into `activity_events`
(app/models/activity_event.py) — a plain log, not a pre-aggregated counter, so concurrent
consumers can never race on a count. Durable: restarting this script resumes from where it left
off instead of reprocessing or silently dropping events.

Never lets one bad event stop the stream, matching `EventPublisher`'s own "this subsystem must
never take down anything else" posture, applied here on the receiving end: an event for a tenant
that can't be resolved (or a malformed payload) is logged and acked, not retried forever.

Run (the real NATS broker this environment already runs; a throwaway orchestrator instance must
be started with NATS_URL set for its publishes to actually reach it — see
scripts/e2e_verify_conversational_capabilities.py's own docstring for the equivalent
OPENROUTER_API_KEY pattern):

    cd services/ai/orchestrator
    venv/bin/python scripts/analytics_event_consumer.py --nats-url nats://127.0.0.1:4222
"""

import argparse
import asyncio
import json
import logging
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401

logger = logging.getLogger("hiva.analytics_event_consumer")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

DURABLE_NAME = "analytics-activity-consumer"
STREAM_NAME = "HIVA_EVENTS"
FILTER_SUBJECT = "hiva.events.capability.>"


async def _insert_activity_row(event: dict) -> None:
    from app.core.database import async_session
    from app.models.activity_event import ActivityEvent
    from app.repositories.tenant_repo import TenantRepository

    async with async_session() as session:
        tenant = await TenantRepository(session).get_by_chatbot_platform_org_id(event["tenant_id"])
        if tenant is None:
            logger.info("Skipping event for unresolvable tenant %r (%s)", event["tenant_id"], event.get("type"))
            return
        session.add(
            ActivityEvent(
                id=uuid.uuid4(),
                event_type=event["type"],
                tenant_id=tenant.tenant_id,
                capability=event.get("capability"),
                capability_version=event.get("capability_version"),
                correlation_id=event.get("correlation_id"),
                actor_id=event.get("actor_id"),
                occurred_at=datetime.fromisoformat(event["occurred_at"]),
            )
        )
        await session.commit()


async def run(nats_url: str, *, max_events: int | None = None) -> int:
    import nats

    processed = 0
    nc = await nats.connect(servers=[nats_url], connect_timeout=5)
    logger.info("Connected to NATS at %s", nats_url)
    try:
        js = nc.jetstream()
        psub = await js.pull_subscribe(subject=FILTER_SUBJECT, durable=DURABLE_NAME, stream=STREAM_NAME)
        logger.info("Durable pull consumer %r ready on %s (%s)", DURABLE_NAME, STREAM_NAME, FILTER_SUBJECT)

        while max_events is None or processed < max_events:
            try:
                msgs = await psub.fetch(10, timeout=5)
            except TimeoutError:
                if max_events is not None:
                    break  # verification runs: stop once nothing more is waiting
                continue  # long-running mode: keep polling forever

            for msg in msgs:
                try:
                    event = json.loads(msg.data)
                    await _insert_activity_row(event)
                except Exception as exc:  # noqa: BLE001 — one bad event must never stop the stream
                    logger.warning("Failed to process event on subject %s: %r", msg.subject, exc)
                await msg.ack()  # ack regardless — a poison message must not be retried forever
                processed += 1
                if max_events is not None and processed >= max_events:
                    break
    finally:
        await nc.close()
    return processed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--nats-url", default="nats://127.0.0.1:4222")
    parser.add_argument(
        "--max-events", type=int, default=None,
        help="Process at most this many events then exit (verification runs). Omit to run forever.",
    )
    args = parser.parse_args()
    count = asyncio.run(run(args.nats_url, max_events=args.max_events))
    logger.info("Processed %d event(s).", count)
