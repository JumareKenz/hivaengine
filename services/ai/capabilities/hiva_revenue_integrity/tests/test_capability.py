"""The composite against a fake invoker: composition through the port only, context passed
through unchanged, inner failures downgraded rather than fatal, contract satisfied."""

import pytest

from shared.fabric.contracts import (
    Capability,
    CapabilityContext,
    CapabilityRequest,
    CapabilityResult,
    CapabilityUnavailable,
    ErrorInfo,
)
from shared.fabric.registry import CapabilityRegistry

from hiva_revenue_integrity import build_capabilities
from hiva_revenue_integrity.capabilities import (
    DOMAIN_CAPABILITIES,
    RevenueIntegrityAssessCapability,
)

CTX = CapabilityContext(tenant_id="tenant-1", roles=["org_admin"], correlation_id="corr-42")


def domain_output(name: str) -> dict:
    return {
        "claims.eligibility": {"verdict": True, "data_gaps": []},
        "claims.price_integrity": {
            "verdict": True, "overbilled_amount": 0.0, "overbilled_lines": 0, "unvalidatable_lines": 0,
        },
        "claims.drug_safety": {"verdict": True, "restriction_flags": []},
        "claims.quality_score": {"quality": {"score": 100.0}},
        "claims.financial_impact": {"impact": {"total_adjustment": 0.0}},
    }[name]


class FakeInvoker:
    def __init__(self, fail: dict[str, Exception] | None = None):
        self.calls: list[tuple[str, dict, CapabilityContext]] = []
        self._fail = fail or {}

    async def invoke(self, name, request, ctx, *, version=None):
        self.calls.append((name, request.payload, ctx))
        if name in self._fail:
            raise self._fail[name]
        return CapabilityResult(
            success=True, capability=name, version="0.1.0", output=domain_output(name)
        )


async def test_composes_every_declared_dependency_through_the_port():
    invoker = FakeInvoker()
    cap = RevenueIntegrityAssessCapability(invoker)
    result = await cap.execute(CapabilityRequest(payload={"claim_id": "CLM-1"}), CTX)

    invoked = {name for name, _, _ in invoker.calls}
    assert invoked == set(DOMAIN_CAPABILITIES.values())
    # composition is exactly the declared dependency list — no undeclared calls, none skipped
    assert sorted(invoked) == cap.descriptor.dependencies
    # the caller's context flows through unchanged: same tenant, same correlation id
    for _, payload, ctx in invoker.calls:
        assert ctx.tenant_id == "tenant-1"
        assert ctx.correlation_id == "corr-42"
        assert payload == {"claim_id": "CLM-1"}
    assert result.success
    assert result.output["assessment"]["action"] == "APPROVE"


async def test_inner_failure_degrades_to_review_not_composite_failure():
    invoker = FakeInvoker(
        fail={"claims.drug_safety": CapabilityUnavailable("upstream down", upstream="x")}
    )
    cap = RevenueIntegrityAssessCapability(invoker)
    result = await cap.execute(CapabilityRequest(payload={"claim_id": "CLM-1"}), CTX)
    assert result.success  # the composite completed with the evidence it had
    assessment = result.output["assessment"]
    assert assessment["action"] == "REVIEW"
    assert assessment["degraded"] is True
    assert result.output["domains"]["drug_safety"]["ok"] is False


async def test_unsuccessful_inner_result_is_a_failed_domain():
    class UnsuccessfulInvoker(FakeInvoker):
        async def invoke(self, name, request, ctx, *, version=None):
            if name == "claims.eligibility":
                return CapabilityResult(
                    success=False, capability=name, version="0.1.0",
                    error=ErrorInfo(code="execution_failed", message="boom"),
                )
            return await super().invoke(name, request, ctx, version=version)

    cap = RevenueIntegrityAssessCapability(UnsuccessfulInvoker())
    result = await cap.execute(CapabilityRequest(payload={"claim_id": "CLM-1"}), CTX)
    assert result.output["domains"]["eligibility"]["ok"] is False
    assert result.output["assessment"]["action"] == "REVIEW"


def test_contract_registers_and_declares_dependencies():
    registry = CapabilityRegistry()
    caps = build_capabilities(FakeInvoker())
    for capability in caps:
        assert isinstance(capability, Capability)
        registry.register(capability)
    d = caps[0].descriptor
    assert d.name == "revenue_integrity.assess_claim"
    assert d.permissions.mutating is False
    assert d.permissions.requires_phi_access is True
    assert d.permissions.timeout_seconds == 300.0
    assert d.dependencies == sorted(DOMAIN_CAPABILITIES.values())


def test_dependency_validation_fails_without_the_claims_family():
    """The registry's cycle/existence validation covers the composition graph: registering the
    composite alone must be rejected — its dependencies don't exist in that registry."""
    registry = CapabilityRegistry()
    for capability in build_capabilities(FakeInvoker()):
        registry.register(capability)
    with pytest.raises(Exception, match="claims\\."):
        registry.validate_dependencies()
