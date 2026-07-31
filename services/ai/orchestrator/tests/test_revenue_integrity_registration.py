"""
revenue_integrity.assess_claim (hiva-revenue-integrity) as served by THIS host: registered with
a real `HostCapabilityInvoker`, its declared dependencies actually exist in the same registry
(proving `build_capability_registry()` now genuinely calls `validate_dependencies()` — Phase 1.5
built that check but nothing invoked it until this composite existed to need it), and an
end-to-end invocation through the real `CapabilityHost` composes real claims.* results.
"""

import pytest

from app.fabric.adapters import HostCapabilityInvoker
from app.fabric.host import CapabilityHost, is_authorized
from app.fabric.registry import build_capability_registry
from shared.fabric.contracts import CapabilityContext, CapabilityRequest
from shared.fabric.ports import CapabilityInvoker
from shared.fabric.registry import CapabilityRegistry


@pytest.fixture(scope="module")
def registry() -> CapabilityRegistry:
    return build_capability_registry()


def test_composite_is_registered_with_its_dependencies_present(registry):
    assert "revenue_integrity.assess_claim" in registry.names()
    descriptor = registry.describe("revenue_integrity.assess_claim", None)
    for dependency in descriptor.dependencies:
        registry.resolve(dependency)  # raises CapabilityNotFound if the graph is broken


def test_build_capability_registry_now_validates_the_graph_itself(monkeypatch):
    """The gap this increment closed: Phase 1.5 shipped `validate_dependencies()` but nothing
    called it (every pre-Phase-2 capability had an empty `dependencies` list, so the omission was
    invisible). `descriptor.dependencies` is frozen at class-definition time — it can't be
    monkeypatched per-test — so this pins the call itself: `build_capability_registry()` must
    invoke `CapabilityRegistry.validate_dependencies()` exactly once on the registry it built, and
    must propagate what it raises rather than swallowing a broken graph."""
    from shared.fabric.registry.capability_registry import CapabilityRegistry as RealRegistry

    calls: list[RealRegistry] = []
    original = RealRegistry.validate_dependencies

    def spy(self):
        calls.append(self)
        return original(self)

    monkeypatch.setattr(RealRegistry, "validate_dependencies", spy)
    registry = build_capability_registry()
    assert calls == [registry]

    def raising(self):
        raise RuntimeError("synthetic broken graph")

    monkeypatch.setattr(RealRegistry, "validate_dependencies", raising)
    with pytest.raises(RuntimeError, match="synthetic broken graph"):
        build_capability_registry()


def test_composite_authorized_like_the_family_it_composes(registry):
    descriptor = registry.describe("revenue_integrity.assess_claim", None)
    assert is_authorized(descriptor, ["org_admin"])
    assert not is_authorized(descriptor, ["org_viewer"])


def test_host_capability_invoker_satisfies_the_port():
    assert isinstance(HostCapabilityInvoker(), CapabilityInvoker)


class _RecordingAuditSink:
    """In-memory AuditSink so this test never touches Postgres — it pins that the composite's
    inner invocations reach *some* real CapabilityHost.invoke() path, which is what the audit
    calls prove; the real Postgres-backed hash chain is covered by test_audit_chain.py."""

    def __init__(self) -> None:
        self.records = []

    async def record(self, record):
        self.records.append(record)


async def test_end_to_end_through_a_real_host_composes_real_claims_results(monkeypatch):
    """Builds a real registry (claims.* + revenue_integrity.*), a real CapabilityHost, and
    invokes the composite — proving inner calls actually run claims.* capabilities rather than a
    test double, all the way through host.invoke()'s authorize/audit machinery. The upstream
    HTTP call itself is faked (no live chatbot_platform needed for a unit-speed test); the E2E
    verification script proves the real upstream round-trip end-to-end against live infra."""
    import hiva_claims_intelligence.capabilities as claims_capabilities
    from hiva_claims_intelligence.base import ClaimsCapabilityBase

    class FakeSecrets:
        async def resolve(self, tenant_id, key):
            from shared.fabric.ports import ResolvedSecret

            return ResolvedSecret(secret="fake-key")

    class FakeUpstream:
        async def vet_claim(self, **kwargs):
            return {
                "claim_id": kwargs["claim_id"],
                "vetting_status": "PASS",
                "checks": [
                    {
                        "check_name": "eligibility_check",
                        "status": "PASS",
                        "reason": "eligible",
                        "remark_text": "eligible",
                        "remark_code": "ELIGIBLE",
                        "submitted_value": None,
                        "recommended_value": None,
                        "variance": None,
                        "details": {"line_id": 1},
                    }
                ],
                "claim_summary": {
                    "total_submitted_amount": 100.0,
                    "total_recommended_amount": 100.0,
                },
                "ai_recommendation": None,
                "metadata": {"vetting_id": "v-1", "checks_run": ["eligibility"]},
            }

        async def probe_health(self):
            return True, "fake"

    monkeypatch.setattr(
        ClaimsCapabilityBase, "_api_key", lambda self, ctx: _immediate("fake-key")
    )

    registry = CapabilityRegistry()
    for cls in claims_capabilities.ALL_CAPABILITY_CLASSES:
        registry.register(cls(secrets=FakeSecrets(), upstream=FakeUpstream()))

    from hiva_revenue_integrity import build_capabilities as build_ri

    audit = _RecordingAuditSink()

    class NullEvents:
        async def publish(self, event):
            pass

    host = CapabilityHost(registry=registry, audit_sink=audit, events=NullEvents())

    class DirectInvoker:
        """Routes through the same host built above, matching HostCapabilityInvoker's contract
        (invoke by name through a real CapabilityHost) without opening a Postgres session."""

        async def invoke(self, name, request, ctx, *, version=None):
            return await host.invoke(name, request, ctx, version=version)

    for capability in build_ri(DirectInvoker()):
        registry.register(capability)

    ctx = CapabilityContext(tenant_id="t1", roles=["org_admin"])
    result = await host.invoke(
        "revenue_integrity.assess_claim",
        CapabilityRequest(payload={"claim_id": "CLM-1"}),
        ctx,
    )

    assert result.success
    assert result.output["assessment"]["action"] == "APPROVE"
    assert set(result.output["domains"]) == {
        "eligibility", "price_integrity", "drug_safety", "quality_score", "financial_impact",
    }
    # five inner invocations + one outer, each audited (invoked + succeeded)
    actions = [r.action for r in audit.records]
    assert actions.count("capability.invoked") == 6
    assert actions.count("capability.succeeded") == 6


async def _immediate(value):
    return value
