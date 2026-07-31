"""
The orchestrator's adoption of the Intelligence Fabric (`shared/fabric/`).

The fabric core defines the contract; this package is where this particular host satisfies it:
adapters that present existing connectors as capabilities, port implementations backed by the
service's real Postgres audit chain and encrypted credential store, and the catalogue of what this
host serves.

Nothing here is imported by `app/graph/**` or `app/tools/**`. The dependency runs one way — the
capability surface is built on top of the existing service, never the other way round — so reverting
this package leaves the orchestrator exactly as it was.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below.
# Python executes a package's __init__ before any of its submodules, so importing it here covers
# every module in this package regardless of which one a caller reaches for first. app/main.py does
# the same on its line 1; tests import app.fabric.* directly and would otherwise miss it.

from app.fabric.adapters import ConnectionSecretResolver, PostgresAuditSink
from app.fabric.connector_capability import ConnectorCapability, QueryInput, QueryOutput
from app.fabric.registry import build_capability_registry, get_capability_registry

__all__ = [
    "ConnectionSecretResolver",
    "ConnectorCapability",
    "PostgresAuditSink",
    "QueryInput",
    "QueryOutput",
    "build_capability_registry",
    "get_capability_registry",
]
