"""Every capability's execute() against a canned upstream: check restriction, output mapping,
tri-state verdicts, and error translation. The real upstream round-trip is covered by the E2E
verification script; what these pin is this package's own logic."""

from datetime import datetime, timedelta, timezone

import pytest

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityRequest,
    CapabilityUnavailable,
    InvalidCapabilityInput,
    PermissionDenied,
)

from hiva_claims_intelligence.capabilities import (
    AnomalyCapability,
    ClaimsValidateCapability,
    DrugSafetyCapability,
    EligibilityCapability,
    FinancialImpactCapability,
    ListRecentClaimsCapability,
    PriceIntegrityCapability,
    PriorAuthorizationFlagCapability,
    QualityScoreCapability,
)
from hiva_claims_intelligence.upstream import UpstreamUnreachable

from tests.fixtures import (
    FakeSecrets,
    FakeUpstream,
    list_claims_response,
    price_check,
    simple_check,
    status_error,
    vet_response,
)

CTX = CapabilityContext(tenant_id="tenant-1", roles=["org_admin"])


def request_for(claim_id: str = "CLM-TEST-1") -> CapabilityRequest:
    return CapabilityRequest(payload={"claim_id": claim_id})


async def test_validate_maps_full_response_and_forwards_options():
    upstream = FakeUpstream(vet_response([price_check("PASS", "PRICE_WITHIN_TOLERANCE")]))
    cap = ClaimsValidateCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(
        CapabilityRequest(
            payload={"claim_id": "CLM-TEST-1", "include_ai_recommendation": False, "checks": ["price"]}
        ),
        CTX,
    )
    assert result.success
    assert result.output["vetting_status"] == "QUERY"
    assert result.output["vetting_id"] is not None
    assert len(result.output["findings"]) == 1
    call = upstream.calls[0]
    assert call["checks"] == ["price"]
    assert call["include_ai_recommendation"] is False
    assert call["api_key"] == "org-api-key"


async def test_price_integrity_classifies_and_sums():
    upstream = FakeUpstream(
        vet_response(
            [
                price_check("FAIL", "PRICE_EXCEEDS_TARIFF", line_id=1, submitted=2000.0, approved=1000.0),
                price_check("QUERY", "PRICE_BELOW_TARIFF", line_id=2, submitted=500.0, approved=1000.0, variance=-50.0),
                price_check("QUERY", "NO_TARIFF", line_id=3, variance=None),
                price_check("PASS", "PRICE_WITHIN_TOLERANCE", line_id=4, submitted=800.0, approved=800.0, variance=0.0),
            ]
        )
    )
    cap = PriceIntegrityCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    out = result.output
    assert upstream.calls[0]["checks"] == ["price"]
    assert out["lines_evaluated"] == 4
    assert out["overbilled_lines"] == 1
    assert out["underbilled_lines"] == 1
    assert out["unvalidatable_lines"] == 1
    assert out["overbilled_amount"] == 1000.0
    assert out["underbilled_amount"] == 500.0
    assert out["verdict"] is False  # a FAIL is present


async def test_price_integrity_verdict_true_when_all_pass():
    upstream = FakeUpstream(
        vet_response([price_check("PASS", "PRICE_WITHIN_TOLERANCE", variance=0.0)], status="PASS")
    )
    cap = PriceIntegrityCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert result.output["verdict"] is True


async def test_eligibility_tri_state_undetermined_on_data_gap():
    upstream = FakeUpstream(
        vet_response([simple_check("eligibility_check", "QUERY", "NO_ENROLLEE_DATA")])
    )
    cap = EligibilityCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert upstream.calls[0]["checks"] == ["eligibility"]
    assert result.output["verdict"] is None
    assert result.output["data_gaps"] == ["NO_ENROLLEE_DATA"]


async def test_eligibility_fail_is_false():
    upstream = FakeUpstream(
        vet_response([simple_check("eligibility_check", "FAIL", "SERVICE_AFTER_TERMINATION")])
    )
    cap = EligibilityCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert result.output["verdict"] is False


async def test_drug_safety_flags_and_counts():
    upstream = FakeUpstream(
        vet_response(
            [
                simple_check("dosage_validation", "QUERY", "HIGH_QUANTITY_PER_DAY"),
                simple_check("drug_flag_check", "QUERY", "CONTROLLED_SUBSTANCE"),
                simple_check("drug_flag_check", "PASS", "NO_RESTRICTIONS"),
            ]
        )
    )
    cap = DrugSafetyCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    out = result.output
    assert upstream.calls[0]["checks"] == ["dosage", "drug_flags"]
    assert out["restriction_flags"] == ["CONTROLLED_SUBSTANCE"]
    assert out["dosage_issues"] == 1
    assert out["restriction_issues"] == 1
    assert out["verdict"] is None


async def test_prior_auth_flag_detects_requires_prior_auth():
    upstream = FakeUpstream(
        vet_response(
            [
                simple_check("drug_flag_check", "QUERY", "REQUIRES_PRIOR_AUTH"),
                simple_check("drug_flag_check", "QUERY", "REQUIRES_PRIOR_AUTH"),
            ]
        )
    )
    cap = PriorAuthorizationFlagCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    out = result.output
    assert upstream.calls[0]["checks"] == ["drug_flags"]
    assert out["lines_requiring_prior_auth"] == 2
    assert out["verdict"] is False


async def test_prior_auth_flag_true_when_only_other_restrictions_present():
    """PRIOR_AUTH_CODES is a narrower lens than RESTRICTION_FLAG_CODES — a claim flagged
    CONTROLLED_SUBSTANCE but not REQUIRES_PRIOR_AUTH must verdict true here, even though
    claims.drug_safety would report a restriction on the same claim."""
    upstream = FakeUpstream(
        vet_response([simple_check("drug_flag_check", "QUERY", "CONTROLLED_SUBSTANCE")])
    )
    cap = PriorAuthorizationFlagCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert result.output["lines_requiring_prior_auth"] == 0
    assert result.output["verdict"] is True


async def test_prior_auth_flag_undetermined_on_data_gap():
    upstream = FakeUpstream(
        vet_response([simple_check("drug_flag_check", "QUERY", "DRUG_NOT_IN_CATALOG")])
    )
    cap = PriorAuthorizationFlagCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert result.output["verdict"] is None
    assert result.output["lines_requiring_prior_auth"] == 0


async def test_anomaly_surfaces_only_deviations():
    upstream = FakeUpstream(
        vet_response(
            [
                price_check("QUERY", "PRICE_ABOVE_TYPICAL", variance=35.0),
                price_check("PASS", "PRICE_WITHIN_TOLERANCE", variance=0.0),
                simple_check("dosage_validation", "QUERY", "HIGH_QUANTITY_PER_DAY"),
                simple_check("eligibility_check", "PASS", "ELIGIBLE"),
            ]
        )
    )
    cap = AnomalyCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    out = result.output
    assert out["anomaly_count"] == 2
    assert out["max_price_variance_pct"] == 35.0
    codes = {a["remark_code"] for a in out["anomalies"]}
    assert codes == {"PRICE_ABOVE_TYPICAL", "HIGH_QUANTITY_PER_DAY"}


async def test_quality_score_runs_full_suite_without_llm():
    upstream = FakeUpstream(vet_response([simple_check("eligibility_check", "FAIL", "ENROLLEE_NOT_ACTIVE")]))
    cap = QualityScoreCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    call = upstream.calls[0]
    assert call["checks"] is None  # full suite
    assert call["include_ai_recommendation"] is False  # derivations never pay for the LLM
    assert result.output["quality"]["score"] == 60.0
    assert result.output["quality"]["grade"] == "C"


async def test_financial_impact_uses_summary_totals():
    upstream = FakeUpstream(
        vet_response([price_check("FAIL", "PRICE_EXCEEDS_TARIFF", submitted=2000.0, approved=1000.0)])
    )
    cap = FinancialImpactCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    impact = result.output["impact"]
    assert impact["overbilled_exposure"] == 1000.0
    assert impact["total_adjustment"] == 1000.0


# ── credential and error translation ──────────────────────────────────────────


async def test_missing_credential_is_permission_denied_with_guidance():
    cap = ClaimsValidateCapability(
        secrets=FakeSecrets(secret=None),
        upstream=FakeUpstream(vet_response([])),
    )
    with pytest.raises(PermissionDenied, match="connector_type='claimify'"):
        await cap.execute(request_for(), CTX)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (404, InvalidCapabilityInput),
        (400, InvalidCapabilityInput),
        (422, CapabilityUnavailable),
        (401, PermissionDenied),
        (429, CapabilityUnavailable),
        (500, CapabilityUnavailable),
    ],
)
async def test_upstream_status_translation(status, expected):
    cap = PriceIntegrityCapability(
        secrets=FakeSecrets(), upstream=FakeUpstream(error=status_error(status))
    )
    with pytest.raises(expected):
        await cap.execute(request_for(), CTX)


async def test_unreachable_upstream_is_capability_unavailable():
    cap = EligibilityCapability(
        secrets=FakeSecrets(), upstream=FakeUpstream(error=UpstreamUnreachable("connect refused"))
    )
    with pytest.raises(CapabilityUnavailable, match="could not be reached"):
        await cap.execute(request_for(), CTX)


async def test_invalid_payload_rejected_before_any_upstream_call():
    upstream = FakeUpstream(vet_response([]))
    cap = ClaimsValidateCapability(secrets=FakeSecrets(), upstream=upstream)
    with pytest.raises(Exception):
        await cap.execute(CapabilityRequest(payload={"claim_id": ""}), CTX)
    assert upstream.calls == []


async def test_list_recent_forwards_explicit_since_and_limit():
    upstream = FakeUpstream(list_claims_response())
    cap = ListRecentClaimsCapability(secrets=FakeSecrets(), upstream=upstream)

    result = await cap.execute(
        CapabilityRequest(payload={"since": "2026-07-01T00:00:00+00:00", "limit": 5}), CTX
    )

    assert result.success
    assert result.output["count"] == 2
    assert [c["claim_id"] for c in result.output["claims"]] == ["CLM-TEST-1", "CLM-TEST-2"]
    call = upstream.calls[0]
    assert call["limit"] == 5
    assert call["since"].isoformat() == "2026-07-01T00:00:00+00:00"
    assert call["api_key"] == "org-api-key"


async def test_list_recent_defaults_to_last_24_hours():
    upstream = FakeUpstream(list_claims_response(claims=[]))
    cap = ListRecentClaimsCapability(secrets=FakeSecrets(), upstream=upstream)

    before = datetime.now(timezone.utc)
    result = await cap.execute(CapabilityRequest(payload={}), CTX)
    after = datetime.now(timezone.utc)

    assert result.output["count"] == 0
    call = upstream.calls[0]
    assert call["limit"] == 20
    assert before - timedelta(hours=24, seconds=5) <= call["since"] <= after - timedelta(hours=24) + timedelta(seconds=5)


async def test_list_recent_rejects_limit_above_the_bound():
    upstream = FakeUpstream(list_claims_response())
    cap = ListRecentClaimsCapability(secrets=FakeSecrets(), upstream=upstream)
    with pytest.raises(Exception):
        await cap.execute(CapabilityRequest(payload={"limit": 51}), CTX)
    assert upstream.calls == []


async def test_list_recent_unmapped_org_is_capability_unavailable():
    """422 from GET /vetting/claims means "org not linked to a HIP agency" — a distinct message
    from the single-claim vetting route's 422 ("claim DB unreachable")."""
    upstream = FakeUpstream(error=status_error(422))
    cap = ListRecentClaimsCapability(secrets=FakeSecrets(), upstream=upstream)
    with pytest.raises(CapabilityUnavailable, match="not linked to a HIP agency"):
        await cap.execute(CapabilityRequest(payload={}), CTX)
