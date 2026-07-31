"""
The orchestrator's capability catalogue: which capabilities this host serves.

Explicit registration of first-party capabilities, then entry-point discovery of any installed
third-party ones. Both paths land in the same registry and are indistinguishable to a caller — which
is the point. A capability shipped in a separate package needs no edit here; this file lists what
*this repository* provides, not what the platform is capable of hosting.

The connector-backed entries reuse the very same connector instances the graph uses
(`build_default_connector_registry`), rather than constructing a second set. One connection pool, one
credential cache, one set of upstream clients — and no possibility of the capability surface and the
conversational surface disagreeing about a tenant's configuration because they were built separately.
"""

import logging

from app.tools.registry import ConnectorRegistry, build_default_connector_registry
from shared.fabric.contracts import Stability
from shared.fabric.registry import CapabilityRegistry, discover_capabilities

from app.fabric.adapters import ConnectionSecretResolver
from app.fabric.claimify import ClaimifyCapability
from app.fabric.connector_capability import ConnectorCapability

logger = logging.getLogger("hiva.fabric.registry")


def register_connector_capabilities(
    capabilities: CapabilityRegistry, connectors: ConnectorRegistry
) -> None:
    """Exposes each read-capable connector under a capability name.

    Names are dotted by domain rather than by connector type (`data.query`, not `universal_sql`)
    because the name is the public contract: a tenant asking `data.query` should not have to know
    which engine answers it, and the answer changing from `universal_sql` to something else later
    must not be a breaking API change.

    `dhis2` is the exception that proves the rule — it gets its own name because it is genuinely a
    different question surface (DHIS2 analytics semantics), not an implementation detail of a generic
    one. It is also, per `connectors/base.py`, the only connector in the codebase that knows what a
    "facility" or "indicator" is.
    """
    specs = [
        (
            "universal_sql",
            {
                "name": "data.query",
                "title": "Query structured data",
                "description": (
                    "Answer a natural-language question against the tenant's connected SQL or Mongo "
                    "source. Domain-agnostic: works against any connected schema."
                ),
                "category": "data",
                "stability": Stability.BETA,
            },
        ),
        (
            "dhis2",
            {
                "name": "data.query_dhis2",
                "title": "Query DHIS2",
                "description": (
                    "Answer a natural-language question against the tenant's DHIS2 instance using "
                    "DHIS2 analytics semantics (indicators, org units, periods)."
                ),
                "category": "data",
                "stability": Stability.BETA,
            },
        ),
        (
            "documents",
            {
                "name": "research.query",
                "title": "Query documents",
                "description": (
                    "Answer a natural-language question against the tenant's document/knowledge base "
                    "via retrieval-augmented generation."
                ),
                "category": "research",
                "stability": Stability.BETA,
            },
        ),
        (
            "rest_api",
            {
                "name": "data.query_rest_api",
                "title": "Query a REST API",
                "description": (
                    "Answer a natural-language question by translating it into a call against one of "
                    "the tenant's registered REST APIs."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
            },
        ),
    ]

    for connector_type, descriptor_kwargs in specs:
        try:
            connector = connectors.get(connector_type)
        except KeyError:
            # A connector this host doesn't have registered is a configuration difference, not a
            # fatal error — the remaining capabilities must still be served.
            logger.warning("Connector %r is not registered; skipping its capability.", connector_type)
            continue

        capabilities.register(ConnectorCapability(connector, **descriptor_kwargs))


def register_cross_service_capabilities(capabilities: CapabilityRegistry) -> None:
    """Capabilities that live in another service and are reached over HTTP.

    Kept separate from the connector-backed ones because the distinction is real: these have an
    upstream that can be genuinely health-checked, they own their own input contract rather than
    sharing `QueryInput`, and they demonstrate that a capability need not live in this repository's
    orchestrator at all.
    """
    capabilities.register(ClaimifyCapability(secrets=ConnectionSecretResolver()))


def build_capability_registry(connectors: ConnectorRegistry | None = None) -> CapabilityRegistry:
    """Assembles the full catalogue this host serves.

    `strict=False` on discovery: a broken third-party plugin must not stop the orchestrator from
    starting and serving its own capabilities. The failure is logged with the entry point named.
    """
    registry = CapabilityRegistry()
    register_connector_capabilities(registry, connectors or build_default_connector_registry())
    register_cross_service_capabilities(registry)
    discover_capabilities(registry)

    logger.info("Capability registry built with %d capabilities: %s", len(registry), registry.names())
    return registry


_capability_registry: CapabilityRegistry | None = None


def get_capability_registry() -> CapabilityRegistry:
    """Lazy singleton, matching `get_tool_registry()`/`get_model_router()`'s established pattern in
    this codebase rather than introducing a different lifecycle for the same kind of object."""
    global _capability_registry
    if _capability_registry is None:
        _capability_registry = build_capability_registry()
    return _capability_registry
