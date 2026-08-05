"""
Concrete port implementations that ship with the fabric.

Everything here touches I/O, which is why it lives outside the core. Imports are arranged so that
adapters requiring an optional dependency (`nats-py`) only need it when actually constructed — a host
with no broker imports this package without installing NATS.
"""

from shared.fabric.adapters.approval import NullApprovalStore
from shared.fabric.adapters.events import (
    DEFAULT_STREAM_NAME,
    JetStreamEventPublisher,
    LoggingEventPublisher,
    NullEventPublisher,
)
from shared.fabric.adapters.lifecycle import NullLifecycleStore

__all__ = [
    "DEFAULT_STREAM_NAME",
    "JetStreamEventPublisher",
    "LoggingEventPublisher",
    "NullApprovalStore",
    "NullEventPublisher",
    "NullLifecycleStore",
]
