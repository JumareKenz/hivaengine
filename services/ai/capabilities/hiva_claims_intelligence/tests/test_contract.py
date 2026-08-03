"""Capability-contract tests: the family registers cleanly in the real CapabilityRegistry,
satisfies the runtime-checkable Capability protocol, publishes valid schemas, and declares an
honest dependency graph. These are the tests PHASE2.md calls mandatory for every family."""

from shared.fabric.contracts import Capability
from shared.fabric.registry import CapabilityRegistry

from hiva_claims_intelligence import build_capabilities
from hiva_claims_intelligence.capabilities import ALL_CAPABILITY_CLASSES

from tests.fixtures import FakeSecrets

EXPECTED_NAMES = {
    "claims.validate",
    "claims.price_integrity",
    "claims.eligibility",
    "claims.drug_safety",
    "claims.prior_authorization_flag",
    "claims.anomaly",
    "claims.quality_score",
    "claims.financial_impact",
    "claims.list_recent",
}


def build_family():
    return build_capabilities(FakeSecrets(), chatbot_platform_base_url="http://127.0.0.1:8400")


def test_family_registers_in_real_registry_with_valid_graph():
    registry = CapabilityRegistry()
    for capability in build_family():
        registry.register(capability)
    assert set(registry.names()) == EXPECTED_NAMES
    registry.validate_dependencies()  # existence + cycles across the whole graph


def test_every_capability_satisfies_the_protocol():
    for capability in build_family():
        assert isinstance(capability, Capability)


def test_descriptors_are_uniform_and_honest():
    for cls in ALL_CAPABILITY_CLASSES:
        d = cls.descriptor
        assert d.category == "claims"
        assert d.owner == "hiva-claims-intelligence"
        assert d.permissions.mutating is False
        assert d.permissions.requires_approval is False
        assert d.permissions.requires_phi_access is True, d.name
        assert d.permissions.timeout_seconds is not None, f"{d.name} must declare a timeout"
        assert d.permissions.required_roles == ["org_admin"]
        # no capability in this family invokes another through the fabric today — declaring
        # dependencies it doesn't have would be as dishonest as omitting ones it did
        assert d.dependencies == []


def test_schemas_derive_from_models_and_serialize():
    # claim_id is universal across every *projection/derivation* capability (one claim in, one
    # typed interpretation out) — claims.list_recent is the family's one discovery capability,
    # genuinely claim_id-less by design (it finds claim_ids, it doesn't take one).
    claim_id_exempt = {"claims.list_recent"}
    for cls in ALL_CAPABILITY_CLASSES:
        d = cls.descriptor
        dumped = d.model_dump(mode="json")
        assert dumped["input_schema"].get("properties"), d.name
        assert dumped["output_schema"].get("properties"), d.name
        if d.name not in claim_id_exempt:
            assert "claim_id" in dumped["input_schema"]["properties"], d.name


def test_no_gated_feature_is_registered_without_a_rulepack():
    """The disposition table's promise: coding/unbundling/modifier/contract capabilities do not
    exist in the catalogue unless a rule pack enables them (none is installed here)."""
    from hiva_claims_intelligence.rulepacks import installed_rulepacks

    assert installed_rulepacks() == []
    gated_fragments = ("coding", "unbundling", "modifier", "contract", "upcoding", "necessity")
    for name in EXPECTED_NAMES:
        assert not any(fragment in name for fragment in gated_fragments)
