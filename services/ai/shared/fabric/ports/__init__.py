"""
The hexagonal boundary: everything the fabric core needs the outside world to do for it.

These are Protocols only — no implementations, no imports of Postgres/NATS/HTTP libraries. The core
depends on these; adapters satisfy them. That inversion is what lets the same capability run inside
the orchestrator (Postgres audit chain, NATS JetStream) and inside a test (in-memory fakes) with no
change to the capability or to the host's invocation logic.

Each port is deliberately narrow. `AuditSink` can only append; there is no update or delete method
to call, which is the interface-level counterpart to the database-level `REVOKE UPDATE, DELETE` that
makes the orchestrator's audit chain append-only for real.
"""

from shared.fabric.ports.approval import ApprovalRecord, ApprovalStatus, ApprovalStore
from shared.fabric.ports.audit import AuditRecord, AuditSink
from shared.fabric.ports.events import EventPublisher, EventType, PlatformEvent
from shared.fabric.ports.introspection import CapabilityIntrospector
from shared.fabric.ports.invoker import CapabilityInvoker
from shared.fabric.ports.lifecycle import LifecycleState, LifecycleStore
from shared.fabric.ports.secrets import ResolvedSecret, SecretResolver

__all__ = [
    "ApprovalRecord",
    "ApprovalStatus",
    "ApprovalStore",
    "AuditRecord",
    "AuditSink",
    "CapabilityIntrospector",
    "CapabilityInvoker",
    "EventPublisher",
    "EventType",
    "LifecycleState",
    "LifecycleStore",
    "PlatformEvent",
    "ResolvedSecret",
    "SecretResolver",
]
