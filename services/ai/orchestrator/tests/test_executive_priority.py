"""The claims-risk scoring policy is the contract — exact ordering, exact join behavior. Mirrors
hiva_revenue_integrity's own tests/test_assessment.py in spirit: the policy IS the product."""

from app.fabric.executive import prioritize_claims_risk


def _revenue_row(claim_id: str, action: str | None = None, error: str | None = None) -> dict:
    return {
        "item": {"claim_id": claim_id},
        "output": None if error else {"claim_id": claim_id, "assessment": {"action": action}},
        "error": error,
        "approval_required": False,
    }


def _anomaly_row(
    claim_id: str, count: int = 0, variance: float | None = None, error: str | None = None
) -> dict:
    return {
        "item": {"claim_id": claim_id},
        "output": None
        if error
        else {"claim_id": claim_id, "anomaly_count": count, "max_price_variance_pct": variance},
        "error": error,
        "approval_required": False,
    }


def test_empty_input_returns_empty_output():
    result = prioritize_claims_risk([], [])
    assert result.ranked_claims == []
    assert result.count == 0


def test_action_severity_ordering_reject_beats_everything():
    revenue = [
        _revenue_row("c-approve", action="APPROVE"),
        _revenue_row("c-review", action="REVIEW"),
        _revenue_row("c-recover", action="RECOVER_OVERBILLING"),
        _revenue_row("c-reject", action="REJECT"),
    ]
    result = prioritize_claims_risk(revenue, [])
    assert [row.claim_id for row in result.ranked_claims] == [
        "c-reject",
        "c-recover",
        "c-review",
        "c-approve",
    ]


def test_anomaly_count_and_variance_increase_score():
    revenue = [_revenue_row("c1", action="APPROVE")]
    anomaly = [_anomaly_row("c1", count=3, variance=42.0)]
    result = prioritize_claims_risk(revenue, anomaly)
    row = result.ranked_claims[0]
    assert row.priority_score == 0.0 + min(3 * 10.0, 50.0) + 42.0 * 0.2
    assert row.anomaly_count == 3
    assert row.max_price_variance_pct == 42.0
    assert any("3 anomalies" in reason for reason in row.reasons)


def test_anomaly_count_is_capped():
    revenue = [_revenue_row("c1", action="APPROVE")]
    anomaly = [_anomaly_row("c1", count=1000, variance=0.0)]
    result = prioritize_claims_risk(revenue, anomaly)
    assert result.ranked_claims[0].priority_score == 50.0  # ANOMALY_COUNT_CAP


def test_revenue_error_scored_as_review_equivalent():
    revenue = [_revenue_row("c1", error="revenue_integrity.assess_claim blew up")]
    result = prioritize_claims_risk(revenue, [])
    row = result.ranked_claims[0]
    assert row.priority_score == 40.0  # REVIEW weight
    assert row.revenue_action is None
    assert row.revenue_error == "revenue_integrity.assess_claim blew up"
    assert any("revenue assessment failed" in reason for reason in row.reasons)


def test_anomaly_error_scored_with_data_gap_penalty():
    revenue = [_revenue_row("c1", action="APPROVE")]
    anomaly = [_anomaly_row("c1", error="claims.anomaly blew up")]
    result = prioritize_claims_risk(revenue, anomaly)
    row = result.ranked_claims[0]
    assert row.priority_score == 20.0  # ANOMALY_ERROR_WEIGHT
    assert row.anomaly_error == "claims.anomaly blew up"
    assert any("anomaly check failed" in reason for reason in row.reasons)


def test_claim_present_only_on_revenue_side_is_still_surfaced():
    revenue = [_revenue_row("c1", action="REVIEW")]
    result = prioritize_claims_risk(revenue, [])
    assert [row.claim_id for row in result.ranked_claims] == ["c1"]
    assert result.ranked_claims[0].anomaly_count == 0


def test_claim_present_only_on_anomaly_side_is_still_surfaced():
    anomaly = [_anomaly_row("c1", count=2)]
    result = prioritize_claims_risk([], anomaly)
    assert [row.claim_id for row in result.ranked_claims] == ["c1"]
    assert result.ranked_claims[0].revenue_action is None


def test_deterministic_tiebreak_by_claim_id():
    revenue = [
        _revenue_row("c-z", action="REVIEW"),
        _revenue_row("c-a", action="REVIEW"),
    ]
    result = prioritize_claims_risk(revenue, [])
    assert [row.claim_id for row in result.ranked_claims] == ["c-a", "c-z"]


def test_both_signals_combine_and_a_flagged_claim_outranks_a_clean_one():
    revenue = [
        _revenue_row("clean", action="APPROVE"),
        _revenue_row("flagged", action="RECOVER_OVERBILLING"),
    ]
    anomaly = [
        _anomaly_row("clean", count=0),
        _anomaly_row("flagged", count=2, variance=15.0),
    ]
    result = prioritize_claims_risk(revenue, anomaly)
    assert [row.claim_id for row in result.ranked_claims] == ["flagged", "clean"]
    assert result.count == 2
