"""
Unit tests for dosage validation check.

No test file existed for this check before — added as part of Decision
Engine pillar gap analysis (see /root/.claude/plans/splendid-conjuring-dream.md,
"Milestone 8"/"Milestone 9"). Covers the fallback (no drug_stats) path;
DEFAULT_MAX_DAYS_SUPPLY=90, DEFAULT_MIN_DAYS_SUPPLY=1,
DEFAULT_MAX_QUANTITY_PER_DAY=10 per checks/dosage.py.
"""

from decimal import Decimal

from app.services.vetting.checks.dosage import check_dosage_validity
from app.services.vetting.checks.base import CheckStatus


def test_dosage_pass():
    """Quantity/days supply within normal ranges."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001", "quantity": Decimal("30"), "days_supply": 30},
    ]
    drugs = {"DRG001": {"drug_name": "Amoxicillin"}}

    results = check_dosage_validity(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.PASS
    assert results[0].remark_code == "DOSAGE_VALID"


def test_dosage_skips_non_drug_lines():
    """Service lines without a drug_code are not drug items — skipped entirely."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC001", "quantity": Decimal("1")},
    ]

    results = check_dosage_validity(service_lines, drugs={})

    assert results == []


def test_dosage_drug_not_in_catalog():
    """Drug code not found in the catalog."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG999", "quantity": Decimal("30"), "days_supply": 30},
    ]

    results = check_dosage_validity(service_lines, drugs={})

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "DRUG_NOT_IN_CATALOG"


def test_dosage_fail_exceeds_max_days_supply():
    """Days supply beyond the fallback max (90 days) fails."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001", "quantity": Decimal("100"), "days_supply": 91},
    ]
    drugs = {"DRG001": {"drug_name": "Amoxicillin"}}

    results = check_dosage_validity(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "INVALID_DAYS_SUPPLY"


def test_dosage_fail_below_min_days_supply():
    """Zero or negative days supply fails (below DEFAULT_MIN_DAYS_SUPPLY=1)."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001", "quantity": Decimal("10"), "days_supply": 0},
    ]
    drugs = {"DRG001": {"drug_name": "Amoxicillin"}}

    results = check_dosage_validity(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "INVALID_DAYS_SUPPLY"


def test_dosage_query_high_quantity_per_day():
    """Quantity per day above DEFAULT_MAX_QUANTITY_PER_DAY (10) queries."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001", "quantity": Decimal("330"), "days_supply": 30},
    ]
    drugs = {"DRG001": {"drug_name": "Amoxicillin"}}

    results = check_dosage_validity(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "HIGH_QUANTITY_PER_DAY"


def test_dosage_query_incomplete_data():
    """Missing quantity or days_supply queries for manual review."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001", "quantity": None, "days_supply": None},
    ]
    drugs = {"DRG001": {"drug_name": "Amoxicillin"}}

    results = check_dosage_validity(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "INCOMPLETE_DOSAGE_DATA"


def test_dosage_one_result_per_drug_line():
    """Contract check: exactly one CheckResult per drug line, mixed outcomes."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001", "quantity": Decimal("30"), "days_supply": 30},  # pass
        {"line_id": 2, "drug_code": "DRG999", "quantity": Decimal("30"), "days_supply": 30},  # not in catalog
        {"line_id": 3, "service_code": "SVC001"},  # not a drug line — no result at all
    ]
    drugs = {"DRG001": {"drug_name": "Amoxicillin"}}

    results = check_dosage_validity(service_lines, drugs)

    assert len(results) == 2
    assert [r.details["line_id"] for r in results] == [1, 2]
