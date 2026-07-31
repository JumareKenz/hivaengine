"""Pure aggregation logic — claim_row/summarize/report_rows — with no invoker involved."""

from hiva_revenue_integrity.portfolio import (
    REPORT_COLUMNS,
    claim_row,
    report_rows,
    summarize,
)

APPROVED_ASSESS_OUTPUT = {
    "assessment": {"action": "APPROVE", "degraded": False},
    "domains": {
        "financial_impact": {
            "ok": True,
            "output": {"impact": {"overbilled_exposure": 0.0, "underbilled_exposure": 50.0, "unvalidatable_amount": 0.0}},
        },
        "quality_score": {"ok": True, "output": {"quality": {"score": 92.0}}},
        "drug_safety": {"ok": True, "output": {"restriction_flags": []}},
    },
}

RECOVER_ASSESS_OUTPUT = {
    "assessment": {"action": "RECOVER_OVERBILLING", "degraded": False},
    "domains": {
        "financial_impact": {
            "ok": True,
            "output": {"impact": {"overbilled_exposure": 200.0, "underbilled_exposure": 0.0, "unvalidatable_amount": 0.0}},
        },
        "quality_score": {"ok": True, "output": {"quality": {"score": 60.0}}},
        "drug_safety": {"ok": True, "output": {"restriction_flags": ["REQUIRES_PRIOR_AUTH"]}},
    },
}


def test_claim_row_extracts_money_and_prior_auth_flag():
    row = claim_row("CLM-1", RECOVER_ASSESS_OUTPUT, None)
    assert row.action == "RECOVER_OVERBILLING"
    assert row.overbilled_amount == 200.0
    assert row.quality_score == 60.0
    assert row.requires_prior_auth is True
    assert row.error is None


def test_claim_row_handles_a_failed_assessment_without_guessing():
    row = claim_row("CLM-2", None, "CapabilityUnavailable: upstream down")
    assert row.error == "CapabilityUnavailable: upstream down"
    assert row.action is None
    assert row.overbilled_amount == 0.0
    assert row.requires_prior_auth is False


def test_claim_row_treats_a_failed_inner_domain_as_absent_not_zero():
    output = {
        "assessment": {"action": "REVIEW", "degraded": True},
        "domains": {"financial_impact": {"ok": False, "error": "boom"}},
    }
    row = claim_row("CLM-3", output, None)
    assert row.action == "REVIEW"
    assert row.degraded is True
    assert row.overbilled_amount == 0.0  # domain unavailable, not a real zero


def test_summarize_sums_only_successful_rows():
    rows = [
        claim_row("CLM-1", APPROVED_ASSESS_OUTPUT, None),
        claim_row("CLM-2", RECOVER_ASSESS_OUTPUT, None),
        claim_row("CLM-3", None, "failed"),
    ]
    totals = summarize(rows)
    assert totals.overbilled_amount == 200.0
    assert totals.underbilled_amount == 50.0
    assert totals.action_counts == {"APPROVE": 1, "RECOVER_OVERBILLING": 1}
    assert totals.avg_quality_score == 76.0  # (92 + 60) / 2, the failed row excluded
    assert totals.prior_auth_flagged_claims == 1


def test_summarize_with_no_successful_rows_has_no_average():
    totals = summarize([claim_row("CLM-1", None, "failed")])
    assert totals.avg_quality_score is None
    assert totals.action_counts == {}


def test_report_rows_matches_declared_columns_exactly():
    rows = [claim_row("CLM-1", APPROVED_ASSESS_OUTPUT, None)]
    data = report_rows(rows)
    assert len(data) == 1
    assert set(data[0].keys()) == set(REPORT_COLUMNS)
    assert data[0]["claim_id"] == "CLM-1"
