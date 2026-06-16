"""
Unit tests for eligibility check.
"""

from app.services.vetting.checks.eligibility import check_enrollee_eligibility
from app.services.vetting.checks.base import CheckStatus


def test_eligibility_pass():
    """Active enrollee within enrollment period."""
    claim = {
        "claim_id": "CLM-001",
        "claim_date": "2026-06-15",
    }
    enrollee = {
        "enrollee_id": "ENR-001",
        "status": "active",
        "enrollment_date": "2025-01-01",
        "termination_date": None,
    }
    plan = {
        "plan_name": "Gold Plus",
    }

    results = check_enrollee_eligibility(claim, enrollee, plan, [])

    assert len(results) == 1
    assert results[0].status == CheckStatus.PASS
    assert results[0].remark_code == "ELIGIBLE"


def test_eligibility_fail_inactive():
    """Enrollee status is not active."""
    claim = {
        "claim_id": "CLM-001",
        "claim_date": "2026-06-15",
    }
    enrollee = {
        "enrollee_id": "ENR-001",
        "status": "inactive",
        "enrollment_date": "2025-01-01",
        "termination_date": None,
    }

    results = check_enrollee_eligibility(claim, enrollee, None, [])

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "ENROLLEE_NOT_ACTIVE"


def test_eligibility_fail_before_enrollment():
    """Service date before enrollment date."""
    claim = {
        "claim_id": "CLM-001",
        "claim_date": "2024-12-01",
    }
    enrollee = {
        "enrollee_id": "ENR-001",
        "status": "active",
        "enrollment_date": "2025-01-01",
        "termination_date": None,
    }

    results = check_enrollee_eligibility(claim, enrollee, None, [])

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "SERVICE_BEFORE_ENROLLMENT"


def test_eligibility_fail_after_termination():
    """Service date after termination date."""
    claim = {
        "claim_id": "CLM-001",
        "claim_date": "2026-07-01",
    }
    enrollee = {
        "enrollee_id": "ENR-001",
        "status": "active",
        "enrollment_date": "2025-01-01",
        "termination_date": "2026-06-30",
    }

    results = check_enrollee_eligibility(claim, enrollee, None, [])

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "SERVICE_AFTER_TERMINATION"
