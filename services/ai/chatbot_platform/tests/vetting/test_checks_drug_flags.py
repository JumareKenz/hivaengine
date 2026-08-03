"""
Unit tests for drug restriction/flag check.

No test file existed for this check before — added as part of Decision
Engine pillar gap analysis (see /root/.claude/plans/splendid-conjuring-dream.md,
"Milestone 9"). Covers the check-priority order (prior auth > high-cost
biologic > controlled substance > brand-with-generic > duplicate class) and
documents a real contract inconsistency versus price.py/dosage.py — see
test_drug_flags_clean_lines_produce_no_result_when_other_lines_are_flagged.
"""

from app.services.vetting.checks.drug_flags import check_drug_restrictions
from app.services.vetting.checks.base import CheckStatus


def test_drug_flags_no_restrictions_all_clean():
    """No flags anywhere -> single aggregate PASS result."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001"},
    ]
    drugs = {"DRG001": {"drug_name": "Paracetamol", "is_generic": True}}

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.PASS
    assert results[0].remark_code == "NO_RESTRICTIONS"


def test_drug_flags_skips_non_drug_and_uncataloged_lines():
    """Lines without drug_code, or drugs not in the catalog, contribute nothing
    (uncataloged drugs are already flagged by the dosage check, per the
    inline comment in drug_flags.py)."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC001"},
        {"line_id": 2, "drug_code": "DRG999"},
    ]

    results = check_drug_restrictions(service_lines, drugs={})

    assert len(results) == 1
    assert results[0].remark_code == "NO_RESTRICTIONS"


def test_drug_flags_requires_prior_auth():
    service_lines = [{"line_id": 1, "drug_code": "DRG001"}]
    drugs = {
        "DRG001": {
            "drug_name": "Adalimumab",
            "requires_prior_auth": True,
            "restrictions": "Specialist prescription required",
        }
    }

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "REQUIRES_PRIOR_AUTH"


def test_drug_flags_high_cost_biologic():
    """Prior-auth check takes precedence over the biologic check when a drug
    matches both (drug_name contains a biologic keyword but requires_prior_auth
    is not set) — this test uses a biologic with no prior-auth flag set."""
    service_lines = [{"line_id": 1, "drug_code": "DRG001"}]
    drugs = {"DRG001": {"drug_name": "Trastuzumab", "requires_prior_auth": False}}

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "HIGH_COST_BIOLOGIC"


def test_drug_flags_controlled_substance():
    service_lines = [{"line_id": 1, "drug_code": "DRG001"}]
    drugs = {"DRG001": {"drug_name": "Tramadol", "requires_prior_auth": False}}

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "CONTROLLED_SUBSTANCE"


def test_drug_flags_brand_with_generic_available():
    service_lines = [{"line_id": 1, "drug_code": "DRG001"}]
    drugs = {
        "DRG001": {
            "drug_name": "Panadol",
            "is_generic": False,
            "generic_available": True,
            "generic_alternative": "Paracetamol",
        }
    }

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "BRAND_WITH_GENERIC_AVAILABLE"


def test_drug_flags_brand_without_generic_available_is_clean():
    """Explicitly branded but no generic alternative exists -> falls through
    to no-flag (contributes to the aggregate PASS if nothing else is flagged)."""
    service_lines = [{"line_id": 1, "drug_code": "DRG001"}]
    drugs = {"DRG001": {"drug_name": "SpecialtyDrug", "is_generic": False, "generic_available": False}}

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].remark_code == "NO_RESTRICTIONS"


def test_drug_flags_duplicate_drug_class():
    """Second drug from the same therapeutic class as an earlier line is flagged;
    the first occurrence establishes the baseline and is not itself flagged."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001"},
        {"line_id": 2, "drug_code": "DRG002"},
    ]
    drugs = {
        "DRG001": {"drug_name": "Amlodipine", "drug_class": "Calcium Channel Blocker"},
        "DRG002": {"drug_name": "Nifedipine", "drug_class": "Calcium Channel Blocker"},
    }

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1
    assert results[0].details["line_id"] == 2
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "DUPLICATE_DRUG_CLASS"


def test_drug_flags_clean_lines_produce_no_result_when_other_lines_are_flagged():
    """
    Documents a real contract inconsistency (see Milestone 9 in the plan doc):
    unlike price.py/dosage.py, which always emit exactly one CheckResult per
    service line, drug_flags.py only emits a result for FLAGGED lines. Once
    ANY line is flagged, the aggregate "no restrictions" fallback never fires,
    so clean lines on that same claim produce zero audit-trail entries for
    this check — the number of results here is 1 (the flagged line), not 2
    (one per drug line), even though both lines were evaluated.
    """
    service_lines = [
        {"line_id": 1, "drug_code": "DRG001"},  # clean
        {"line_id": 2, "drug_code": "DRG002"},  # flagged
    ]
    drugs = {
        "DRG001": {"drug_name": "Paracetamol", "is_generic": True},
        "DRG002": {"drug_name": "Tramadol"},
    }

    results = check_drug_restrictions(service_lines, drugs)

    assert len(results) == 1  # not 2 — the clean line (1) has no corresponding result
    assert results[0].details["line_id"] == 2
    assert results[0].remark_code == "CONTROLLED_SUBSTANCE"
