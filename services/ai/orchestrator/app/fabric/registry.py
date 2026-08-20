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
from shared.fabric.contracts import CapabilityDomain, Stability
from shared.fabric.registry import CapabilityRegistry, discover_capabilities

from app.fabric.adapters import ConnectionSecretResolver
from app.fabric.hivatrace import HivaTraceCapability
from app.fabric.connector_capability import ConnectorCapability
from app.fabric.schema_capability import SchemaCapability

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
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["analytics", "health_information_exchange"],
                "documentation": "docs/platform/PHASE2.md §8 (Phase 2E — Universal Healthcare Query)",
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
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["population_health", "health_information_exchange"],
                "documentation": "docs/platform/PHASE2.md §8 (Phase 2E — Universal Healthcare Query)",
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
                "domain": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
                "supported_healthcare_domains": ["clinical_knowledge_management"],
                "documentation": "docs/platform/PHASE2.md §6 (Phase 2C — Knowledge Intelligence)",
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
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["analytics"],
                "documentation": "docs/platform/PHASE2.md §8 (Phase 2E — Universal Healthcare Query)",
            },
        ),
        (
            "fhir",
            {
                "name": "data.query_fhir",
                "title": "Query a FHIR server",
                "description": (
                    "Answer a natural-language question against the tenant's FHIR server by picking "
                    "a real resource type and search params from its own live CapabilityStatement."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["health_information_exchange", "clinical_documentation"],
                "documentation": "docs/platform/PHASE4-COMPOSITION-ENGINE.md (Phase 4 Connectors — FHIR)",
            },
        ),
        (
            "pubmed",
            {
                "name": "research.query_pubmed",
                "title": "Search PubMed literature",
                "description": (
                    "Search NCBI PubMed for real published medical literature matching a "
                    "natural-language question. External literature search, distinct from "
                    "research.query (the tenant's own uploaded document corpus)."
                ),
                "category": "research",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
                "supported_healthcare_domains": ["clinical_knowledge_management"],
                "documentation": "docs/platform/PHASE2.md §6 (Phase 2C — Knowledge Intelligence)",
            },
        ),
        (
            "tabular",
            {
                "name": "data.query_uploads",
                "title": "Query an uploaded dataset",
                "description": (
                    "Answer a natural-language question against a specific structured dataset "
                    "uploaded via POST /api/v2/data/uploads (Phase B). Pass the dataset's id as "
                    "connection_id. Kept separate from data.query — an uploaded spreadsheet and "
                    "the tenant's live connected database are not silently federated."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["analytics"],
                "documentation": "docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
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

    register_schema_capabilities(capabilities, connectors)
    register_document_inventory_capabilities(capabilities, connectors)


def register_document_inventory_capabilities(
    capabilities: CapabilityRegistry, connectors: ConnectorRegistry
) -> None:
    """`research.list_documents` — a real document inventory, over the SAME `documents` connector
    instance `research.query`/`research.schema` already use (one connection pool, one credential
    cache). Not folded into the generic connector-capability `specs` loop above:
    `ListDocumentsCapability` isn't a `ConnectorCapability`/`SchemaCapability` (those only ever
    call `query`/`fetch_schema`) — it wraps `DocumentsConnector.list_documents` directly, a method
    with no equivalent on any other connector. See app/fabric/document_inventory.py.
    """
    try:
        documents_connector = connectors.get("documents")
    except KeyError:
        logger.warning("Connector 'documents' is not registered; skipping research.list_documents.")
        return

    from app.fabric.document_inventory import build_capabilities as build_document_inventory_capabilities

    for capability in build_document_inventory_capabilities(documents_connector):
        capabilities.register(capability)


def register_schema_capabilities(
    capabilities: CapabilityRegistry, connectors: ConnectorRegistry
) -> None:
    """Phase 2E: every connector already implements `fetch_schema()`; this exposes it as an
    invokable capability, one per existing query capability, over the SAME connector instances
    (see `register_connector_capabilities` — one connection pool, one credential cache). No new
    upstream calls: `universal_sql`'s `fetch_schema()` already hits the real, live
    `GET /api/v2/platform/schema` route. See docs/platform/PHASE2.md §8.
    """
    specs = [
        (
            "universal_sql",
            {
                "name": "data.schema",
                "title": "Describe structured data's schema",
                "description": (
                    "Structured schema snapshot (tables, columns, types, keys, row estimates) for "
                    "the tenant's connected SQL or Mongo source — cache-first, backed by the same "
                    "introspection data.query answers questions against."
                ),
                "category": "data",
                "stability": Stability.BETA,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["analytics", "health_information_exchange"],
                "documentation": "docs/platform/PHASE2.md §8 (Phase 2E — Universal Healthcare Query)",
            },
        ),
        (
            "dhis2",
            {
                "name": "data.schema_dhis2",
                "title": "Describe DHIS2's schema",
                "description": (
                    "The semantic entities the DHIS2 connector understands (organisation units, "
                    "data elements, periods). Live metadata enumeration is not wired at this "
                    "layer yet — see the connector's own source for the honest boundary."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["population_health", "health_information_exchange"],
                "documentation": "docs/platform/PHASE2.md §8 (Phase 2E — Universal Healthcare Query)",
            },
        ),
        (
            "documents",
            {
                "name": "research.schema",
                "title": "Describe the document corpus",
                "description": (
                    "Identity of the tenant's document corpus (name, description) — no document-"
                    "listing endpoint exists at chatbot_platform's public API layer, so this is "
                    "best-effort corpus identity, not a document inventory."
                ),
                "category": "research",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
                "supported_healthcare_domains": ["clinical_knowledge_management"],
                "documentation": "docs/platform/PHASE2.md §6 (Phase 2C — Knowledge Intelligence)",
            },
        ),
        (
            "rest_api",
            {
                "name": "data.schema_rest_api",
                "title": "Describe registered REST endpoints",
                "description": (
                    "The tenant's actually-registered REST API endpoints (name, method, path, "
                    "params) that data.query_rest_api can translate natural-language questions "
                    "against."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["analytics"],
                "documentation": "docs/platform/PHASE2.md §8 (Phase 2E — Universal Healthcare Query)",
            },
        ),
        (
            "fhir",
            {
                "name": "data.schema_fhir",
                "title": "Describe the FHIR server's schema",
                "description": (
                    "The tenant's FHIR server's real, live-queried search-type-capable resource "
                    "types and their search parameters, straight from its own CapabilityStatement."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["health_information_exchange", "clinical_documentation"],
                "documentation": "docs/platform/PHASE4-COMPOSITION-ENGINE.md (Phase 4 Connectors — FHIR)",
            },
        ),
        (
            "pubmed",
            {
                "name": "research.schema_pubmed",
                "title": "Describe the PubMed article schema",
                "description": (
                    "The fixed field set research.query_pubmed's results are shaped as (pmid, "
                    "title, journal, pubdate, authors, doi, pubtypes) — NCBI's own esummary "
                    "field set, not a live schema discovery (there is nothing to discover; the "
                    "shape is fixed)."
                ),
                "category": "research",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
                "supported_healthcare_domains": ["clinical_knowledge_management"],
                "documentation": "docs/platform/PHASE2.md §6 (Phase 2C — Knowledge Intelligence)",
            },
        ),
        (
            "tabular",
            {
                "name": "data.schema_uploads",
                "title": "Describe an uploaded dataset's schema",
                "description": (
                    "Column names, inferred types, and PHI classification for a specific uploaded "
                    "dataset. Pass the dataset's id as connection_id."
                ),
                "category": "data",
                "stability": Stability.EXPERIMENTAL,
                "domain": CapabilityDomain.DATA_INTELLIGENCE,
                "supported_healthcare_domains": ["analytics"],
                "documentation": "docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
            },
        ),
    ]

    for connector_type, descriptor_kwargs in specs:
        try:
            connector = connectors.get(connector_type)
        except KeyError:
            logger.warning(
                "Connector %r is not registered; skipping its schema capability.", connector_type
            )
            continue

        capabilities.register(SchemaCapability(connector, **descriptor_kwargs))


def register_cross_service_capabilities(capabilities: CapabilityRegistry) -> None:
    """Capabilities that live in another service and are reached over HTTP.

    Kept separate from the connector-backed ones because the distinction is real: these have an
    upstream that can be genuinely health-checked, they own their own input contract rather than
    sharing `QueryInput`, and they demonstrate that a capability need not live in this repository's
    orchestrator at all.
    """
    capabilities.register(HivaTraceCapability(secrets=ConnectionSecretResolver()))
    register_claims_intelligence(capabilities)
    register_revenue_integrity(capabilities)
    register_knowledge_intelligence(capabilities)
    register_reporting(capabilities)


def register_claims_intelligence(capabilities: CapabilityRegistry) -> None:
    """The Phase 2A claims.* family (services/ai/capabilities/hiva_claims_intelligence).

    Explicit registration with injected host ports rather than entry-point discovery, because the
    family needs this host's SecretResolver — the ADR-008 pattern. `claimify.vet_claim` stays
    registered above, untouched: existing callers keep their contract while `claims.validate`
    supersedes it functionally.

    Import failure is a configuration difference, not a fatal error (the package simply isn't
    installed in this environment) — same posture as a missing connector above.
    """
    try:
        from hiva_claims_intelligence import build_capabilities as build_claims_capabilities
    except ImportError:
        logger.warning("hiva-claims-intelligence is not installed; skipping the claims.* family.")
        return

    from app.core.config import settings

    for capability in build_claims_capabilities(
        ConnectionSecretResolver(),
        chatbot_platform_base_url=settings.CHATBOT_PLATFORM_BASE_URL,
    ):
        capabilities.register(capability)


def register_revenue_integrity(capabilities: CapabilityRegistry) -> None:
    """The Phase 2 revenue_integrity.* family (services/ai/capabilities/hiva_revenue_integrity).

    A composite capability: it never imports or holds another capability, it calls its declared
    dependencies (all in the claims.* family) through an injected `CapabilityInvoker`
    (`HostCapabilityInvoker`, app/fabric/adapters.py) — a real `CapabilityHost` per inner call, so
    every composed invocation gets its own authorization/lifecycle/audit/event pass under the
    original caller's context. See ADR-008.

    Registered after `register_claims_intelligence` in source order, but that ordering is not a
    correctness requirement: `build_capability_registry()` calls `validate_dependencies()` once
    after every registration path (explicit + entry-point discovery) finishes, so the complete
    graph is checked regardless of registration order — see the call site there.
    """
    try:
        from hiva_revenue_integrity import build_capabilities as build_revenue_integrity_capabilities
    except ImportError:
        logger.warning(
            "hiva-revenue-integrity is not installed; skipping the revenue_integrity.* family."
        )
        return

    from app.fabric.adapters import HostCapabilityInvoker

    for capability in build_revenue_integrity_capabilities(HostCapabilityInvoker()):
        capabilities.register(capability)


def register_knowledge_intelligence(capabilities: CapabilityRegistry) -> None:
    """The Phase 2C knowledge.* family (services/ai/capabilities/hiva_knowledge).

    Explicit registration for the same reason as claims: the family needs this host's
    SecretResolver, so entry-point discovery (which instantiates with zero arguments) can't wire
    it. Shares the existing `documents` connection credential with `research.query` — see the
    package's module docstring.
    """
    try:
        from hiva_knowledge import build_capabilities as build_knowledge_capabilities
    except ImportError:
        logger.warning("hiva-knowledge is not installed; skipping the knowledge.* family.")
        return

    from app.core.config import settings

    for capability in build_knowledge_capabilities(
        ConnectionSecretResolver(),
        chatbot_platform_base_url=settings.CHATBOT_PLATFORM_BASE_URL,
    ):
        capabilities.register(capability)


def register_reporting(capabilities: CapabilityRegistry) -> None:
    """The Phase 2D reporting.* family (services/ai/capabilities/hiva_reporting).

    No `SecretResolver` needed: `reporting.render`'s pdf/pptx paths forward the caller's own
    bearer token to admin_chat's export route (which authorizes per-caller via the same RS256
    JWT shape `shared.auth` already verifies), and its csv path calls no upstream at all. Still
    registered explicitly, alongside its siblings, so the admin_chat base URL is configured in
    one place rather than duplicated.

    Does not expose report delivery (email) or scheduling — see PHASE2.md §7 for why: delivery
    is mutating/approval-gated and reachable only through the conversational governance gate
    (ADR-005), and scheduling is a larger surface deferred to a later increment.
    """
    try:
        from hiva_reporting import build_capabilities as build_reporting_capabilities
    except ImportError:
        logger.warning("hiva-reporting is not installed; skipping the reporting.* family.")
        return

    from app.core.config import settings

    for capability in build_reporting_capabilities(admin_chat_base_url=settings.ADMIN_CHAT_BASE_URL):
        capabilities.register(capability)


def register_clinical_intelligence(capabilities: CapabilityRegistry) -> None:
    """The Phase 2B cdi.* family (services/ai/capabilities/hiva_cdi).

    Explicit registration for the same reason as `register_executive_capabilities`: neither
    `cdi.terminology_lookup` nor `cdi.extract_concepts` needs a host-injected port — both are
    pure local computation over data/models `hiva_cdi.build_capabilities()` loads itself. Unlike
    every other family here, this package's own `build_capabilities()` already handles its
    *internal* optional dependency (the `nlp` extra) gracefully — `cdi.terminology_lookup` still
    registers even when `cdi.extract_concepts` can't. This try/except only covers the package
    being absent entirely, same posture as every other family here.
    """
    try:
        from hiva_cdi import build_capabilities as build_clinical_intelligence_capabilities
    except ImportError:
        logger.warning("hiva-cdi is not installed; skipping the cdi.* family.")
        return

    for capability in build_clinical_intelligence_capabilities():
        capabilities.register(capability)


def register_executive_capabilities(capabilities: CapabilityRegistry) -> None:
    """`executive.*` — capabilities with no upstream at all, pure computation over other
    capabilities' outputs. Kept apart from `register_cross_service_capabilities` because that
    grouping's own docstring is specifically about capabilities reachable over HTTP with a real
    health-checkable upstream; this one has neither.
    """
    from app.fabric.executive import PrioritizeClaimsRiskCapability

    capabilities.register(PrioritizeClaimsRiskCapability())


def register_collaboration_capabilities(capabilities: CapabilityRegistry) -> None:
    """`collaboration.*` — same "no upstream at all" posture as `register_executive_capabilities`,
    except each of these three makes its own LLM call (the model router, already an in-process
    singleton) rather than being pure computation. See `app/fabric/collaboration.py`'s own
    docstring for why this is the first capability family to do that.
    """
    from app.fabric.collaboration import build_capabilities as build_collaboration_capabilities

    for capability in build_collaboration_capabilities():
        capabilities.register(capability)


def register_compliance_capabilities(capabilities: CapabilityRegistry) -> None:
    """`compliance.*` — same "no upstream at all" posture as `register_executive_capabilities`:
    both capabilities read only this host's own database (real audit_events rows), nothing
    external to health-check. See `app/fabric/compliance.py`'s own docstring for the tenant-id
    translation and `details`-exclusion reasoning.
    """
    from app.fabric.compliance import build_capabilities as build_compliance_capabilities

    for capability in build_compliance_capabilities():
        capabilities.register(capability)


def register_phi_classification(capabilities: CapabilityRegistry, connectors: ConnectorRegistry) -> None:
    """`data.suggest_phi_classification` / `data.confirm_phi_classification` (ADR-011,
    app/fabric/phi_classification.py). Takes the same `ConnectorRegistry` instance every
    connector-backed capability shares — `suggest`'s schema introspection reuses whichever
    connector a tenant's connection already resolves to, not a second one."""
    from app.fabric.phi_classification import build_capabilities as build_phi_classification_capabilities

    for capability in build_phi_classification_capabilities(connectors):
        capabilities.register(capability)


def register_phi_reidentify(capabilities: CapabilityRegistry) -> None:
    """`data.reidentify` (ADR-011, ADR-012, app/fabric/phi_reidentify.py) — no upstream, no
    injected connector: it reads only `phi_token_vault`, which lives on HIVA Connect (see
    app/core/phi_vault_database.py), not this host's own database. Registered separately from
    `register_phi_classification` because it needs no `ConnectorRegistry` at all,
    matching `register_executive_capabilities`'s "no upstream" posture rather than the
    connector-dependent one."""
    from app.fabric.phi_reidentify import build_capabilities as build_phi_reidentify_capabilities

    for capability in build_phi_reidentify_capabilities():
        capabilities.register(capability)


def register_phi_resolve_provider_names(capabilities: CapabilityRegistry) -> None:
    """`data.resolve_provider_names` (HIVA Connect migration,
    app/fabric/phi_resolve_provider_names.py) — reads only `structured_datasets`/
    `structured_dataset_columns`, this host's own database, to make its classification decision;
    never touches the PHI vault itself (it mints a ticket, same as `data.reidentify` post-
    migration). Registered separately for the same reason `register_phi_reidentify` is."""
    from app.fabric.phi_resolve_provider_names import (
        build_capabilities as build_phi_resolve_provider_names_capabilities,
    )

    for capability in build_phi_resolve_provider_names_capabilities():
        capabilities.register(capability)


def register_structured_dataset_correction(capabilities: CapabilityRegistry) -> None:
    """`data.correct_upload_classification` (ADR-011 fast-follow,
    app/fabric/structured_dataset_correction.py) — no upstream, no injected connector: reads/writes
    only `structured_datasets`/`structured_dataset_columns`/`structured_dataset_rows`, this host's
    own database. Registered separately for the same reason `register_phi_reidentify` is."""
    from app.fabric.structured_dataset_correction import (
        build_capabilities as build_structured_dataset_correction_capabilities,
    )

    for capability in build_structured_dataset_correction_capabilities():
        capabilities.register(capability)


def register_dataset_vocabulary_correction(capabilities: CapabilityRegistry) -> None:
    """`data.correct_dataset_vocabulary` (Hivadox `src` schema fast-follow,
    app/fabric/dataset_vocabulary_correction.py) — no upstream, no injected connector: reads/writes
    only `structured_datasets`/`structured_dataset_columns`, this host's own database. Registered
    separately for the same reason `register_structured_dataset_correction` is."""
    from app.fabric.dataset_vocabulary_correction import (
        build_capabilities as build_dataset_vocabulary_correction_capabilities,
    )

    for capability in build_dataset_vocabulary_correction_capabilities():
        capabilities.register(capability)


def register_insight_capabilities(capabilities: CapabilityRegistry) -> None:
    """`data.list_uploads` + `insight.*` (Hivadox Phase 2, app/fabric/insight.py) — no upstream:
    `data.list_uploads` and `insight.generate_findings` read only this host's own database,
    `insight.prioritize_findings` is pure computation, `insight.executive_summary` calls only the
    in-process model router. Same "no upstream at all" posture as
    `register_executive_capabilities`."""
    from app.fabric.insight import build_capabilities as build_insight_capabilities

    for capability in build_insight_capabilities():
        capabilities.register(capability)


def register_user_erasure(capabilities: CapabilityRegistry) -> None:
    """`data.erase_user` (ADR-013, app/fabric/user_erasure.py) — no upstream, no injected
    connector: deletes/tombstones only this host's own database (conversations, messages,
    memories, checkpointer tables, audit_events). Registered separately for the same reason
    `register_phi_reidentify` is."""
    from app.fabric.user_erasure import build_capabilities as build_user_erasure_capabilities

    for capability in build_user_erasure_capabilities():
        capabilities.register(capability)


def build_capability_registry(connectors: ConnectorRegistry | None = None) -> CapabilityRegistry:
    """Assembles the full catalogue this host serves.

    `strict=False` on discovery: a broken third-party plugin must not stop the orchestrator from
    starting and serving its own capabilities. The failure is logged with the entry point named.
    """
    registry = CapabilityRegistry()
    resolved_connectors = connectors or build_default_connector_registry()
    register_connector_capabilities(registry, resolved_connectors)
    register_cross_service_capabilities(registry)
    register_executive_capabilities(registry)
    register_clinical_intelligence(registry)
    register_collaboration_capabilities(registry)
    register_compliance_capabilities(registry)
    register_phi_classification(registry, resolved_connectors)
    register_phi_reidentify(registry)
    register_phi_resolve_provider_names(registry)
    register_structured_dataset_correction(registry)
    register_dataset_vocabulary_correction(registry)
    register_user_erasure(registry)
    register_insight_capabilities(registry)
    discover_capabilities(registry)

    # Phase 1.5 built dependency validation but nothing called it: every capability up to Phase 2
    # shipped with an empty `dependencies` list, so an unvalidated graph was trivially valid.
    # revenue_integrity.assess_claim is the first capability to actually declare dependencies —
    # this is the point at which "validated once after registration completes" (the contract's own
    # docstring, shared/fabric/contracts/capability.py) has to become true rather than aspirational.
    # A broken graph is a deployment bug; it must fail the host at startup, not surface as a
    # confusing runtime error the first time someone invokes the composite.
    registry.validate_dependencies()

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
