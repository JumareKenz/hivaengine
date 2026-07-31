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
    PortfolioReportCapability,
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


def test_build_capabilities_returns_both_composites():
    caps = build_capabilities(FakeInvoker())
    names = {c.descriptor.name for c in caps}
    assert names == {"revenue_integrity.assess_claim", "revenue_integrity.portfolio_report"}


# ── revenue_integrity.portfolio_report ─────────────────────────────────────────


def assess_output(
    claim_id: str, action: str = "APPROVE", overbilled: float = 0.0, prior_auth: bool = False
) -> dict:
    return {
        "claim_id": claim_id,
        "assessment": {"action": action, "degraded": False, "rationale": []},
        "domains": {
            "financial_impact": {
                "capability": "claims.financial_impact",
                "ok": True,
                "output": {
                    "impact": {
                        "overbilled_exposure": overbilled,
                        "underbilled_exposure": 0.0,
                        "unvalidatable_amount": 0.0,
                    }
                },
            },
            "quality_score": {
                "capability": "claims.quality_score",
                "ok": True,
                "output": {"quality": {"score": 90.0}},
            },
            "drug_safety": {
                "capability": "claims.drug_safety",
                "ok": True,
                "output": {"restriction_flags": ["REQUIRES_PRIOR_AUTH"] if prior_auth else []},
            },
        },
    }


class PortfolioFakeInvoker:
    """Handles both names PortfolioReportCapability calls: revenue_integrity.assess_claim (per
    claim_id, from a caller-supplied map) and reporting.render (a fixed canned response)."""

    def __init__(
        self,
        assess_by_claim: dict[str, dict] | None = None,
        fail_claims: set[str] | None = None,
        render_fail: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._assess_by_claim = assess_by_claim or {}
        self._fail_claims = fail_claims or set()
        self._render_fail = render_fail

    async def invoke(self, name, request, ctx, *, version=None):
        self.calls.append((name, request.payload))
        if name == "revenue_integrity.assess_claim":
            claim_id = request.payload["claim_id"]
            if claim_id in self._fail_claims:
                raise CapabilityUnavailable("assessment down", upstream="x")
            output = self._assess_by_claim.get(claim_id, assess_output(claim_id))
            return CapabilityResult(success=True, capability=name, version="0.1.0", output=output)
        if name == "reporting.render":
            if self._render_fail:
                raise self._render_fail
            return CapabilityResult(
                success=True,
                capability=name,
                version="0.1.0",
                output={
                    "format": request.payload["format"],
                    "content_type": "text/csv",
                    "filename": "report.csv",
                    "size_bytes": 123,
                    "content_base64": "abc",
                },
            )
        raise AssertionError(f"unexpected invoke: {name}")


async def test_portfolio_report_aggregates_and_renders():
    invoker = PortfolioFakeInvoker(
        assess_by_claim={
            "CLM-1": assess_output("CLM-1", action="APPROVE"),
            "CLM-2": assess_output("CLM-2", action="RECOVER_OVERBILLING", overbilled=100.0, prior_auth=True),
        }
    )
    cap = PortfolioReportCapability(invoker)
    result = await cap.execute(
        CapabilityRequest(payload={"claim_ids": ["CLM-1", "CLM-2"], "format": "csv"}), CTX
    )
    assert result.success
    out = result.output
    assert out["claims_evaluated"] == 2
    assert out["claims_failed"] == 0
    assert out["totals"]["overbilled_amount"] == 100.0
    assert out["totals"]["action_counts"] == {"APPROVE": 1, "RECOVER_OVERBILLING": 1}
    assert out["totals"]["prior_auth_flagged_claims"] == 1
    assert out["report"]["format"] == "csv"

    render_calls = [payload for name, payload in invoker.calls if name == "reporting.render"]
    assert len(render_calls) == 1
    assert render_calls[0]["columns"] == list(render_calls[0]["columns"])  # present, list-shaped
    assert len(render_calls[0]["data"]) == 2


async def test_portfolio_report_survives_a_partial_claim_failure():
    invoker = PortfolioFakeInvoker(fail_claims={"CLM-2"})
    cap = PortfolioReportCapability(invoker)
    result = await cap.execute(
        CapabilityRequest(payload={"claim_ids": ["CLM-1", "CLM-2"]}), CTX
    )
    assert result.success  # one bad claim never fails the whole report
    assert result.output["claims_evaluated"] == 2
    assert result.output["claims_failed"] == 1
    render_calls = [payload for name, payload in invoker.calls if name == "reporting.render"]
    assert len(render_calls) == 1  # still rendered, with the failed row included


async def test_portfolio_report_propagates_render_failure():
    invoker = PortfolioFakeInvoker(render_fail=CapabilityUnavailable("render down", upstream="x"))
    cap = PortfolioReportCapability(invoker)
    with pytest.raises(CapabilityUnavailable):
        await cap.execute(CapabilityRequest(payload={"claim_ids": ["CLM-1"]}), CTX)


async def test_portfolio_report_bounds_concurrent_claim_assessments():
    import asyncio

    from hiva_revenue_integrity.capabilities import MAX_CONCURRENT_CLAIM_ASSESSMENTS

    in_flight = 0
    max_in_flight = 0

    class TrackingInvoker(PortfolioFakeInvoker):
        async def invoke(self, name, request, ctx, *, version=None):
            nonlocal in_flight, max_in_flight
            if name == "revenue_integrity.assess_claim":
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0)
                in_flight -= 1
            return await super().invoke(name, request, ctx, version=version)

    claim_ids = [f"CLM-{i}" for i in range(MAX_CONCURRENT_CLAIM_ASSESSMENTS * 3)]
    cap = PortfolioReportCapability(TrackingInvoker())
    result = await cap.execute(CapabilityRequest(payload={"claim_ids": claim_ids}), CTX)
    assert result.output["claims_evaluated"] == len(claim_ids)
    assert max_in_flight <= MAX_CONCURRENT_CLAIM_ASSESSMENTS


def test_portfolio_report_contract():
    d = PortfolioReportCapability.descriptor
    assert d.name == "revenue_integrity.portfolio_report"
    assert d.permissions.mutating is False
    assert d.permissions.requires_phi_access is True
    assert d.dependencies == sorted(["reporting.render", "revenue_integrity.assess_claim"])
    assert isinstance(d.input_model(claim_ids=["CLM-1"]).claim_ids, list)
