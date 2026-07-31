"""reporting.render (hiva-reporting, Phase 2D) as served by THIS host: registered, resolvable,
authorized to match export.py's own gate (org_viewer and up), additive to everything Phase
1/2A/2A-composite/2C shipped, and NOT mistakenly exposing report delivery (mutating,
approval-gated — reachable only through the conversational governance gate per ADR-005)."""

import pytest

from app.fabric.host import is_authorized
from app.fabric.registry import build_capability_registry
from shared.fabric.registry import CapabilityRegistry


@pytest.fixture(scope="module")
def registry() -> CapabilityRegistry:
    return build_capability_registry()


def test_reporting_render_is_registered(registry):
    assert "reporting.render" in registry.names()


def test_authorized_at_org_viewer_matching_upstream_export_route(registry):
    descriptor = registry.describe("reporting.render", None)
    assert is_authorized(descriptor, ["org_viewer"])
    assert is_authorized(descriptor, ["org_admin"])  # hierarchy: org_admin satisfies org_viewer


def test_read_only_not_approval_gated(registry):
    descriptor = registry.describe("reporting.render", None)
    assert descriptor.permissions.mutating is False
    assert descriptor.permissions.requires_approval is False


def test_no_delivery_or_schedule_capability_is_exposed(registry):
    """Delivery/scheduling are deliberately out of scope for direct invocation (PHASE2.md §7)."""
    names = set(registry.names())
    assert not any(n.startswith("reporting.") and n != "reporting.render" for n in names)


def test_pre_phase2d_capabilities_unaffected(registry):
    names = set(registry.names())
    assert {
        "claimify.vet_claim", "claims.validate", "revenue_integrity.assess_claim",
        "knowledge.answer", "research.query",
    } <= names
