"""
The claims.* family (hiva-claims-intelligence, Phase 2A) as served by THIS host: registered
through the real build_capability_registry(), resolvable, authorized like every other
capability, and — the backward-compatibility half — additive: every capability the registry
served before Phase 2 is still there with an unchanged contract.
"""

import pytest

from app.fabric.host import is_authorized
from app.fabric.registry import build_capability_registry
from shared.fabric.registry import CapabilityRegistry

PRE_PHASE2_NAMES = {
    "data.query",
    "data.query_dhis2",
    "data.query_rest_api",
    "research.query",
    "claimify.vet_claim",
}

CLAIMS_FAMILY = {
    "claims.validate",
    "claims.price_integrity",
    "claims.eligibility",
    "claims.drug_safety",
    "claims.anomaly",
    "claims.quality_score",
    "claims.financial_impact",
}


@pytest.fixture(scope="module")
def registry() -> CapabilityRegistry:
    return build_capability_registry()


def test_claims_family_is_registered(registry):
    assert CLAIMS_FAMILY <= set(registry.names())


def test_pre_phase2_capabilities_unchanged(registry):
    """Backward compatibility: Phase 2 is additive. The five Phase 1 capabilities are still
    served, and claimify.vet_claim is not deprecated while the claims family is experimental."""
    assert PRE_PHASE2_NAMES <= set(registry.names())
    claimify = registry.describe("claimify.vet_claim", None)
    assert claimify.deprecated_since is None
    assert claimify.replaced_by is None


def test_dependency_graph_validates_across_the_whole_registry(registry):
    registry.validate_dependencies()


def test_claims_capabilities_resolve_and_authorize_like_claimify(registry):
    """The family is gated exactly as claimify.vet_claim is: org_admin in, org_viewer out."""
    for name in CLAIMS_FAMILY:
        descriptor = registry.describe(name, None)
        assert is_authorized(descriptor, ["org_admin"]), name
        assert not is_authorized(descriptor, ["org_viewer"]), name


def test_claims_descriptors_publish_schemas_via_catalogue_shape(registry):
    for name in CLAIMS_FAMILY:
        dumped = registry.describe(name, None).model_dump(mode="json")
        assert dumped["input_schema"]["properties"].get("claim_id"), name
        assert dumped["permissions"]["requires_phi_access"] is True, name
