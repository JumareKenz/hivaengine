"""
Chooses which `EventPublisher` this host runs with, from configuration.

Kept out of `main.py` so the decision is testable on its own, and out of `shared/fabric/` because
which publisher to use is a deployment question, not a platform-contract one.

Default is deliberately `NullEventPublisher`: with no `NATS_URL` configured the service runs exactly
as it did before the event bus existed. Publishing is an addition to the platform, not a new
prerequisite for it, and an operator who has not opted in should not get connection warnings on
every request.
"""

import logging

from app.core.config import settings
from shared.fabric.adapters import (
    JetStreamEventPublisher,
    LoggingEventPublisher,
    NullEventPublisher,
)
from shared.fabric.ports import EventPublisher

logger = logging.getLogger("hiva.fabric.events")

_process_publisher: EventPublisher | None = None
"""The publisher the lifespan built, exposed for callers below the request layer (the
ADR-008 `HostCapabilityInvoker`, which cannot reach `app.state`). Set by
`build_event_publisher`, which the lifespan calls exactly once per process."""


def build_event_publisher() -> EventPublisher:
    global _process_publisher
    _process_publisher = _choose_publisher()
    return _process_publisher


def _choose_publisher() -> EventPublisher:
    if settings.NATS_URL:
        logger.info("Event bus: NATS JetStream at %s", settings.NATS_URL)
        return JetStreamEventPublisher(settings.NATS_URL, stream_name=settings.NATS_STREAM_NAME)

    if settings.ENVIRONMENT == "development":
        # Seeing the event stream is more useful than delivering it while developing, and it makes
        # the "which events does this actually emit" question answerable without a broker.
        logger.info("Event bus: logging only (no NATS_URL configured, ENVIRONMENT=development)")
        return LoggingEventPublisher()

    logger.info("Event bus: disabled (no NATS_URL configured)")
    return NullEventPublisher()
