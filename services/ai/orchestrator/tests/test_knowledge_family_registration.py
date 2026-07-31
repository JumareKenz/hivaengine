"""knowledge.answer (hiva-knowledge, Phase 2C) as served by THIS host: registered, resolvable,
authorized like every other capability, additive to everything Phase 1/2A/2A-composite shipped."""

import pytest

from app.fabric.host import is_authorized
from app.fabric.registry import build_capability_registry
from shared.fabric.registry import CapabilityRegistry


@pytest.fixture(scope="module")
def registry() -> CapabilityRegistry:
    return build_capability_registry()


def test_knowledge_answer_is_registered(registry):
    assert "knowledge.answer" in registry.names()


def test_authorized_like_the_rest_of_the_org_admin_surface(registry):
    descriptor = registry.describe("knowledge.answer", None)
    assert is_authorized(descriptor, ["org_admin"])
    assert not is_authorized(descriptor, ["org_viewer"])


def test_publishes_a_richer_contract_than_the_generic_connector_projection(registry):
    """The whole point of a dedicated capability instead of reusing research.query's generic
    QueryOutput: is_grounded and confidence_level must be real, named fields in the schema."""
    dumped = registry.describe("knowledge.answer", None).model_dump(mode="json")
    props = dumped["output_schema"]["properties"]
    assert "is_grounded" in props
    assert "confidence_level" in props
    assert "citations" in props


def test_pre_phase2c_capabilities_unaffected(registry):
    names = set(registry.names())
    assert "research.query" in names  # untouched — still the generic connector projection
    assert {
        "claimify.vet_claim", "claims.validate", "revenue_integrity.assess_claim",
    } <= names
