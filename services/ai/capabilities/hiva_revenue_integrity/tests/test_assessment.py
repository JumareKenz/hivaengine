"""The consolidation policy is the contract — exact actions, exact precedence."""

from hiva_revenue_integrity.assessment import DomainOutcome, assess


def ok(capability: str, output: dict) -> DomainOutcome:
    return DomainOutcome(capability=capability, ok=True, output=output)


def clean_domains() -> dict[str, DomainOutcome]:
    return {
        "eligibility": ok("claims.eligibility", {"verdict": True, "data_gaps": []}),
        "price_integrity": ok(
            "claims.price_integrity",
            {"verdict": True, "overbilled_amount": 0.0, "overbilled_lines": 0, "unvalidatable_lines": 0},
        ),
        "drug_safety": ok("claims.drug_safety", {"verdict": True, "restriction_flags": []}),
        "quality_score": ok("claims.quality_score", {"quality": {"score": 100.0}}),
        "financial_impact": ok("claims.financial_impact", {"impact": {"total_adjustment": 0.0}}),
    }


def test_all_clean_is_approve():
    result = assess(clean_domains())
    assert result.action == "APPROVE"
    assert result.degraded is False


def test_hard_eligibility_failure_is_reject_and_trumps_overbilling():
    domains = clean_domains()
    domains["eligibility"] = ok("claims.eligibility", {"verdict": False, "data_gaps": []})
    domains["price_integrity"].output["overbilled_amount"] = 5000.0
    result = assess(domains)
    assert result.action == "REJECT"


def test_confirmed_overbilling_routes_to_recovery():
    domains = clean_domains()
    domains["price_integrity"] = ok(
        "claims.price_integrity",
        {"verdict": False, "overbilled_amount": 1000.0, "overbilled_lines": 1, "unvalidatable_lines": 0},
    )
    result = assess(domains)
    assert result.action == "RECOVER_OVERBILLING"
    assert any("1000.0 above tariff" in r for r in result.rationale)


def test_undetermined_anything_is_review_never_approve():
    domains = clean_domains()
    domains["eligibility"] = ok("claims.eligibility", {"verdict": None, "data_gaps": ["NO_ENROLLEE_DATA"]})
    result = assess(domains)
    assert result.action == "REVIEW"
    assert any("NO_ENROLLEE_DATA" in r for r in result.rationale)


def test_low_quality_score_alone_forces_review():
    domains = clean_domains()
    domains["quality_score"] = ok("claims.quality_score", {"quality": {"score": 55.0}})
    result = assess(domains)
    assert result.action == "REVIEW"


def test_failed_domain_degrades_and_caps_at_review():
    domains = clean_domains()
    domains["drug_safety"] = DomainOutcome(
        capability="claims.drug_safety", ok=False, error="CapabilityUnavailable: upstream down"
    )
    result = assess(domains)
    assert result.action == "REVIEW"
    assert result.degraded is True
    assert any("unavailable" in r for r in result.rationale)


def test_missing_domain_is_treated_as_unassessable():
    domains = clean_domains()
    del domains["price_integrity"]
    result = assess(domains)
    assert result.action == "REVIEW"
