"""
Inter-service messaging as a port.

HIVA has no event bus today — every service-to-service call is a synchronous `httpx` request, which
means a slow upstream stalls the caller and nothing that happens in one service can be observed by
another without polling it. This port is the seam; `shared/fabric/adapters/nats_publisher.py`
provides the JetStream implementation and `NullEventPublisher` keeps tests and local development
broker-free.

`type` is a plain `str` rather than an enum-typed field: `EventType` supplies the platform's own
lifecycle constants, but a capability or host must be able to emit a domain event without editing
this file. Constraining it would reintroduce exactly the "modify the core to add something" coupling
the fabric exists to remove.
"""

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class EventType(str, Enum):
    """Lifecycle events the *host* emits around every capability invocation. Published from the same
    code path that writes the audit row, so an event cannot exist without its corresponding
    evidence."""

    CAPABILITY_INVOKED = "capability.invoked"
    CAPABILITY_COMPLETED = "capability.completed"
    CAPABILITY_FAILED = "capability.failed"
    CAPABILITY_APPROVAL_REQUIRED = "capability.approval_required"
    CAPABILITY_APPROVAL_RESOLVED = "capability.approval_resolved"
    CAPABILITY_REGISTERED = "capability.registered"


class PlatformEvent(BaseModel):
    """What crosses the bus. Self-describing and tenant-scoped: a subscriber must be able to filter
    and attribute an event without a lookup back into the publisher."""

    type: str
    tenant_id: str

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    correlation_id: str | None = None
    capability: str | None = None
    capability_version: str | None = None
    actor_id: str | None = None

    payload: dict[str, Any] = Field(default_factory=dict)
    """Event-specific data. Must never carry secrets or a full result set — an event says what
    happened so a subscriber can go read the authoritative record, it is not the record."""

    @property
    def subject(self) -> str:
        """NATS subject. The dots already in `type` become subject hierarchy, so a subscriber can
        take `hiva.events.capability.>` for every capability event, or
        `hiva.events.capability.failed.*` for one kind across all tenants.

        Tenant goes last (not first) because the common subscription is "this event type, all
        tenants" — a platform-wide monitor — while per-tenant filtering is the rarer case and is
        still expressible as a full literal subject.
        """
        return f"hiva.events.{self.type}.{self.tenant_id}"


@runtime_checkable
class EventPublisher(Protocol):
    async def publish(self, event: PlatformEvent) -> None:
        """Fire-and-forget from the caller's perspective.

        Implementations must NOT raise on transport failure: an unreachable broker must never turn a
        successful capability invocation into a failed one. Audit is the durable record and it is
        written separately; events are for reacting, not for proving. Log the drop instead.
        """
        ...
