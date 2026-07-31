"""
`EventPublisher` implementations.

The port's central rule — publishing must never raise — is what shapes every design decision here.
An unreachable broker must not turn a successful capability invocation into a failed one. Audit is
the durable record and is written separately; events are for *reacting*, not for proving. So every
failure path in this module ends in a log line and a dropped event, never a propagated exception.

Three implementations, each for a real situation:

- `NullEventPublisher` — tests and any host with no broker configured. Records nothing, costs
  nothing, and lets the whole capability surface work broker-free.
- `LoggingEventPublisher` — local development, where seeing the event stream matters more than
  delivering it.
- `JetStreamEventPublisher` — production. JetStream rather than core NATS because core NATS is
  fire-and-forget with no persistence: a subscriber that is down when an event is published never
  learns it happened. JetStream persists to a stream and replays, which is the difference between
  an event bus and a broadcast.
"""

import asyncio
import json
import logging
from typing import Any

from shared.fabric.ports import PlatformEvent

logger = logging.getLogger("hiva.fabric.events")

DEFAULT_STREAM_NAME = "HIVA_EVENTS"
DEFAULT_SUBJECT_WILDCARD = "hiva.events.>"


class NullEventPublisher:
    """Drops everything. The default when no broker is configured, so the capability surface is
    fully functional without NATS — which keeps the event bus an operational concern rather than a
    hard dependency of every test and local run."""

    async def publish(self, event: PlatformEvent) -> None:
        return None


class LoggingEventPublisher:
    """Writes events to the log instead of a broker. Useful in development, and as a fallback that
    keeps the event stream observable when the real publisher can't connect."""

    def __init__(self, level: int = logging.INFO) -> None:
        self._level = level

    async def publish(self, event: PlatformEvent) -> None:
        logger.log(self._level, "event %s -> %s", event.type, event.subject, extra={"event": event.model_dump(mode="json")})


class JetStreamEventPublisher:
    """Publishes to NATS JetStream.

    Connection is lazy and re-attempted: a broker that is down at startup must not stop the host from
    starting, and one that comes back later should start working again without a restart. `nats-py`
    handles reconnection internally once connected, so the retry logic here only covers the initial
    connect.
    """

    def __init__(
        self,
        servers: str | list[str],
        *,
        stream_name: str = DEFAULT_STREAM_NAME,
        subjects: list[str] | None = None,
        connect_timeout: float = 2.0,
        publish_timeout: float = 2.0,
    ) -> None:
        self._servers = [servers] if isinstance(servers, str) else list(servers)
        self._stream_name = stream_name
        self._subjects = subjects or [DEFAULT_SUBJECT_WILDCARD]
        self._connect_timeout = connect_timeout
        self._publish_timeout = publish_timeout

        self._nc: Any = None
        self._js: Any = None
        self._unavailable_logged = False

    async def connect(self) -> bool:
        """Establishes the connection and ensures the stream exists. Returns whether it worked, so a
        host can log the outcome at startup without treating failure as fatal."""
        if self._js is not None:
            return True

        try:
            import nats
        except ImportError:
            logger.warning("nats-py is not installed; events will be dropped.")
            return False

        try:
            # `asyncio.wait_for` is doing real work here, not belt-and-braces. With
            # max_reconnect_attempts=-1 (infinite), nats-py never gives up on the *initial* connect
            # either — so against an unreachable broker `nats.connect` retries forever instead of
            # raising, and a caller that expected a fast boolean hangs indefinitely. The infinite
            # retries are still what we want *after* a successful connect (a transient broker
            # restart shouldn't need a host restart), so the fix is to bound the first attempt
            # rather than to limit reconnection.
            self._nc = await asyncio.wait_for(
                nats.connect(
                    servers=self._servers,
                    connect_timeout=self._connect_timeout,
                    max_reconnect_attempts=-1,
                    name="hiva-fabric",
                ),
                timeout=self._connect_timeout + 1.0,
            )
            self._js = self._nc.jetstream()
            await self._ensure_stream()
        except Exception as exc:
            logger.warning("Could not connect to NATS at %s: %s. Events will be dropped.", self._servers, exc)
            self._nc = self._js = None
            return False

        logger.info("Connected to NATS JetStream at %s (stream %s)", self._servers, self._stream_name)
        self._unavailable_logged = False
        return True

    async def _ensure_stream(self) -> None:
        """Idempotent: creates the stream if absent, updates its subject list if it exists.

        Doing this from the publisher means a fresh environment works with no manual provisioning
        step — the same reason `scripts/setup_checkpointer.py` exists for the Postgres checkpoint
        tables, except this one is safe to run on every connect.
        """
        from nats.js.api import RetentionPolicy, StreamConfig

        config = StreamConfig(
            name=self._stream_name,
            subjects=self._subjects,
            # Limits retention (not WorkQueue): several independent consumers — an audit mirror, a
            # metrics collector, a future workflow trigger — must each see every event. WorkQueue
            # would let whichever one consumed it first delete it for the others.
            retention=RetentionPolicy.LIMITS,
            # Seconds, not nanoseconds: nats-py converts to nanoseconds itself in
            # StreamConfig.as_dict. Passing nanoseconds here overflows int64 after that second
            # conversion and NATS rejects the request as "invalid JSON" — a genuinely misleading
            # error for a numeric overflow, and one this comment exists to stop recurring.
            max_age=7 * 24 * 60 * 60,
        )

        try:
            await self._js.add_stream(config)
            return
        except Exception as add_error:
            # Only "the stream already exists" justifies falling through to an update. Treating
            # every failure that way loses the original error: the update then fails with an
            # unrelated "stream not found", which is what actually surfaces, and the real cause
            # (a malformed config, say) is never seen.
            try:
                await self._js.stream_info(self._stream_name)
            except Exception:
                raise add_error

        # It exists — reconcile its subject list, so adding a new event family needs no manual step.
        await self._js.update_stream(config)

    async def publish(self, event: PlatformEvent) -> None:
        if self._js is None and not await self.connect():
            self._log_unavailable(event)
            return

        try:
            await self._js.publish(
                event.subject,
                json.dumps(event.model_dump(mode="json")).encode(),
                timeout=self._publish_timeout,
            )
        except Exception as exc:
            # Never propagate. See this module's docstring.
            logger.warning("Dropped event %s (%s): %s", event.type, event.event_id, exc)
            self._js = None  # force a reconnect attempt on the next publish

    def _log_unavailable(self, event: PlatformEvent) -> None:
        """Logs the first drop at WARNING and the rest at DEBUG. A broker that is down for an hour
        would otherwise produce one warning per invocation and bury everything else in the log."""
        if not self._unavailable_logged:
            logger.warning("NATS unavailable; dropping events (first: %s). Further drops at DEBUG.", event.type)
            self._unavailable_logged = True
        else:
            logger.debug("Dropped event %s (NATS unavailable)", event.type)

    async def close(self) -> None:
        if self._nc is not None:
            try:
                await self._nc.drain()
            except Exception as exc:
                logger.debug("Error draining NATS connection: %s", exc)
            finally:
                self._nc = self._js = None
