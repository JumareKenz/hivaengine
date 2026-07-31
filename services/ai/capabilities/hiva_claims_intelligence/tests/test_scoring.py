"""The scoring formulas are the contract (the descriptors document them verbatim), so these
tests pin exact numbers, not just monotonicity."""

from hiva_claims_intelligence.findings import parse_findings
from hiva_claims_intelligence.scoring import financial_impact, quality_score

from tests.fixtures import price_check, simple_check


def test_clean_claim_scores_100():
    findings = parse_findings(
        [
            price_check("PASS", "PRICE_WITHIN_TOLERANCE", variance=0.0),
            simple_check("eligibility_check", "PASS", "ELIGIBLE"),
            simple_check("dosage_validation", "PASS", "DOSAGE_VALID"),
        ]
    )
    result = quality_score(findings)
    assert result.score == 100.0
    assert result.grade == "A"
    assert result.integrity_deduction == 0.0
    assert result.completeness_deduction == 0.0


def test_eligibility_fail_is_weighted_heaviest():
    findings = parse_findings([simple_check("eligibility_check", "FAIL", "ENROLLEE_NOT_ACTIVE")])
    result = quality_score(findings)
    assert result.score == 60.0  # 100 − 40
    assert result.grade == "C"
    assert result.breakdown == {"eligibility_check": 40.0}


def test_data_gaps_deduct_completeness_not_integrity():
    findings = parse_findings(
        [
            price_check("QUERY", "NO_TARIFF", variance=None),
            simple_check("dosage_validation", "QUERY", "INCOMPLETE_DOSAGE_DATA"),
        ]
    )
    result = quality_score(findings)
    assert result.integrity_deduction == 0.0
    assert result.completeness_deduction == 10.0
    assert result.score == 90.0


def test_mixed_findings_floor_at_zero():
    findings = parse_findings(
        [price_check("FAIL", "PRICE_EXCEEDS_TARIFF") for _ in range(5)]
    )
    result = quality_score(findings)
    assert result.score == 0.0
    assert result.grade == "F"


def test_financial_impact_buckets():
    checks = [
        # overbilled: submitted 2000 vs approved 1000 → +1000 delta
        price_check("FAIL", "PRICE_EXCEEDS_TARIFF", line_id=1, submitted=2000.0, approved=1000.0, variance=100.0),
        # underbilled: submitted 500 vs approved 1000 → −500 delta → 500 exposure
        price_check("QUERY", "PRICE_BELOW_TARIFF", line_id=2, submitted=500.0, approved=1000.0, variance=-50.0),
        # within tolerance: contributes to totals only
        price_check("PASS", "PRICE_WITHIN_TOLERANCE", line_id=3, submitted=800.0, approved=800.0, variance=0.0),
    ]
    response_summary = {
        "total_submitted_amount": 3300.0,
        "total_recommended_amount": 2800.0,
    }
    impact = financial_impact(response_summary, parse_findings(checks))
    assert impact.total_adjustment == 500.0
    assert impact.adjustment_pct == 15.15
    assert impact.overbilled_exposure == 1000.0
    assert impact.underbilled_exposure == 500.0
    assert impact.unvalidatable_amount == 0.0
    # PASS lines don't appear as impacts; the two flagged lines do
    assert {i.line_id for i in impact.line_impacts} == {1, 2}


def test_unvalidatable_amount_counts_no_tariff_lines():
    # NO_TARIFF findings carry no line totals — only the submitted unit price
    check = price_check("QUERY", "NO_TARIFF", line_id=9, submitted=1200.0, variance=None)
    check["details"].pop("line_total_submitted")
    check["details"].pop("line_total_approved")
    impact = financial_impact(None, parse_findings([check]))
    assert impact.unvalidatable_amount == 1200.0
    assert impact.total_adjustment is None
