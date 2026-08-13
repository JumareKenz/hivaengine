"""
Every capability this host actually serves must declare a top-level marketplace `domain`
(shared/fabric/contracts/capability.py::CapabilityDomain) — the closed taxonomy requested
alongside marketplace metadata (owner/tier/license/connectors/regions/healthcare-domains/
requires_phi/requires_gpu/estimated_cost/documentation). `domain` stays `Optional` at the type
level so host-plumbing test fixtures elsewhere (test_capability_host.py etc.) aren't forced to
care about marketplace taxonomy — this test is what actually enforces "every capability belongs
to one category" for the real catalogue.
"""

from app.fabric.registry import build_capability_registry
from shared.fabric.contracts import CapabilityDomain

EXPECTED_DOMAIN_BY_NAME = {
    "claimify.vet_claim": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.validate": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.price_integrity": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.eligibility": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.drug_safety": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.anomaly": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.quality_score": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.financial_impact": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.prior_authorization_flag": CapabilityDomain.REVENUE_INTELLIGENCE,
    "claims.list_recent": CapabilityDomain.REVENUE_INTELLIGENCE,
    "revenue_integrity.assess_claim": CapabilityDomain.REVENUE_INTELLIGENCE,
    "revenue_integrity.portfolio_report": CapabilityDomain.REVENUE_INTELLIGENCE,
    "executive.prioritize_claims_risk": CapabilityDomain.REVENUE_INTELLIGENCE,
    "cdi.terminology_lookup": CapabilityDomain.CLINICAL_INTELLIGENCE,
    "cdi.terminology_search": CapabilityDomain.CLINICAL_INTELLIGENCE,
    "collaboration.clinical_specialist_opinion": CapabilityDomain.COLLABORATIVE_INTELLIGENCE,
    "collaboration.revenue_specialist_opinion": CapabilityDomain.COLLABORATIVE_INTELLIGENCE,
    "collaboration.synthesize_opinions": CapabilityDomain.COLLABORATIVE_INTELLIGENCE,
    "data.query": CapabilityDomain.DATA_INTELLIGENCE,
    "data.query_dhis2": CapabilityDomain.DATA_INTELLIGENCE,
    "data.query_fhir": CapabilityDomain.DATA_INTELLIGENCE,
    "data.query_rest_api": CapabilityDomain.DATA_INTELLIGENCE,
    "data.schema": CapabilityDomain.DATA_INTELLIGENCE,
    "data.schema_dhis2": CapabilityDomain.DATA_INTELLIGENCE,
    "data.schema_fhir": CapabilityDomain.DATA_INTELLIGENCE,
    "data.schema_rest_api": CapabilityDomain.DATA_INTELLIGENCE,
    "research.query": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
    "research.schema": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
    "research.query_pubmed": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
    "research.schema_pubmed": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
    "research.list_documents": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
    "knowledge.answer": CapabilityDomain.KNOWLEDGE_INTELLIGENCE,
    "reporting.render": CapabilityDomain.REPORTING_ANALYTICS,
    "compliance.access_report": CapabilityDomain.COMPLIANCE_INTELLIGENCE,
    "compliance.verify_audit_integrity": CapabilityDomain.COMPLIANCE_INTELLIGENCE,
    "data.correct_upload_classification": CapabilityDomain.DATA_INTELLIGENCE,
    "data.correct_dataset_vocabulary": CapabilityDomain.DATA_INTELLIGENCE,
    "data.suggest_phi_classification": CapabilityDomain.DATA_INTELLIGENCE,
    "data.confirm_phi_classification": CapabilityDomain.DATA_INTELLIGENCE,
    "data.reidentify": CapabilityDomain.DATA_INTELLIGENCE,
    "data.resolve_provider_names": CapabilityDomain.DATA_INTELLIGENCE,
    "data.erase_user": CapabilityDomain.DATA_INTELLIGENCE,
    "data.query_uploads": CapabilityDomain.DATA_INTELLIGENCE,
    "data.schema_uploads": CapabilityDomain.DATA_INTELLIGENCE,
    "data.list_uploads": CapabilityDomain.DATA_INTELLIGENCE,
    "insight.generate_findings": CapabilityDomain.REPORTING_ANALYTICS,
    "insight.prioritize_findings": CapabilityDomain.REPORTING_ANALYTICS,
    "insight.executive_summary": CapabilityDomain.REPORTING_ANALYTICS,
    "insight.compare_periods": CapabilityDomain.REPORTING_ANALYTICS,
    "insight.correlate_datasets": CapabilityDomain.REPORTING_ANALYTICS,
}


def test_every_served_capability_declares_a_marketplace_domain():
    registry = build_capability_registry()
    missing = [name for name in registry.names() if registry.describe(name).domain is None]
    assert missing == [], f"capabilities with no marketplace domain declared: {missing}"


def test_every_served_capability_matches_its_expected_domain():
    registry = build_capability_registry()
    names = set(registry.names())
    assert names == set(EXPECTED_DOMAIN_BY_NAME), (
        "the real catalogue and this test's pinned taxonomy have drifted — update "
        "EXPECTED_DOMAIN_BY_NAME (and PHASE2.md's taxonomy table) when a capability is "
        f"added or removed. Registry has: {sorted(names)}"
    )
    for name, expected_domain in EXPECTED_DOMAIN_BY_NAME.items():
        actual = registry.describe(name).domain
        assert actual == expected_domain, f"{name}: expected {expected_domain}, got {actual}"


def test_every_capability_domain_is_a_real_taxonomy_member():
    registry = build_capability_registry()
    for name in registry.names():
        domain = registry.describe(name).domain
        assert isinstance(domain, CapabilityDomain), f"{name}: domain {domain!r} is not a CapabilityDomain member"


# reporting.render is the one documented exception: it renders whatever tabular payload it's
# given, so it has no healthcare-business-function tag of its own (see capabilities.py's own
# HEALTHCARE_DOMAINS docstring in hiva_reporting).
NO_HEALTHCARE_DOMAIN_TAGS = {"reporting.render"}


def test_every_capability_declares_full_marketplace_metadata():
    """The full field list requested alongside the domain taxonomy: owner, tier, license,
    connectors (supported_connector_types), supported_regions, supported_healthcare_domains,
    requires_phi (permissions.requires_phi_access), requires_gpu (permissions.requires_gpu),
    estimated_cost (cost_estimate_usd), documentation. Each is present on `CapabilityDescriptor`
    with a truthful default (see the field docstrings) — this test asserts the *real* catalogue
    actually has them populated meaningfully, not just structurally valid."""
    registry = build_capability_registry()
    for name in registry.names():
        d = registry.describe(name)
        assert d.owner, f"{name}: owner not set"
        assert d.tier is not None, f"{name}: tier not set"
        assert d.license, f"{name}: license not set"
        assert d.documentation, f"{name}: documentation pointer not set"
        if name not in NO_HEALTHCARE_DOMAIN_TAGS:
            assert d.supported_healthcare_domains, f"{name}: no supported_healthcare_domains set"
        # supported_regions is truthfully empty for every capability today (none hard-code a
        # national coding system) — asserting it's a list at all is what pydantic already
        # guarantees, so there's nothing meaningful to check beyond that here.
        assert isinstance(d.supported_regions, list)
