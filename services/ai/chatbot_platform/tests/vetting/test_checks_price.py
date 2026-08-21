"""
Unit tests for price comparison check.
"""

import pytest
from decimal import Decimal

from app.services.vetting.checks.price import check_price_variance
from app.services.vetting.checks.base import CheckStatus


def test_price_check_pass():
    """All prices within tolerance."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC001", "unit_price": Decimal("10500"), "quantity": Decimal("1")},
        {"line_id": 2, "service_code": "SVC002", "unit_price": Decimal("5000"), "quantity": Decimal("1")},
    ]
    tariffs = {
        "SVC001": {"approved_price": Decimal("10000"), "effective_date": "2026-01-01"},
        "SVC002": {"approved_price": Decimal("5000"), "effective_date": "2026-01-01"},
    }

    results = check_price_variance(service_lines, tariffs, tolerance_pct=10.0)

    assert len(results) == 2
    assert results[0].status == CheckStatus.PASS
    assert results[1].status == CheckStatus.PASS


def test_price_check_warn():
    """Some prices exceed tolerance moderately."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC001", "unit_price": Decimal("11000"), "quantity": Decimal("1")},
    ]
    tariffs = {
        "SVC001": {"approved_price": Decimal("10000"), "effective_date": "2026-01-01"},
    }

    results = check_price_variance(service_lines, tariffs, tolerance_pct=5.0)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    # Remark codes are split by severity: PRICE_ABOVE_TYPICAL for QUERY-level
    # violations, PRICE_EXCEEDS_TARIFF reserved for FAIL-level only.
    assert results[0].remark_code == "PRICE_ABOVE_TYPICAL"
    assert results[0].variance == pytest.approx(10.0)


def test_price_check_fail():
    """Prices significantly exceed tariff."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC001", "unit_price": Decimal("20000"), "quantity": Decimal("1")},
    ]
    tariffs = {
        "SVC001": {"approved_price": Decimal("10000"), "effective_date": "2026-01-01"},
    }

    results = check_price_variance(service_lines, tariffs, tolerance_pct=0.0)

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert results[0].remark_code == "PRICE_EXCEEDS_TARIFF"
    assert results[0].variance == pytest.approx(100.0)


def test_price_check_no_tariff():
    """Service has no tariff — should QUERY."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC999", "unit_price": Decimal("10000"), "quantity": Decimal("1")},
    ]
    tariffs = {}

    results = check_price_variance(service_lines, tariffs, tolerance_pct=0.0)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "NO_TARIFF"


def test_price_check_fail_shows_historical_basis_not_flat_tolerance():
    """A stats-driven FAIL must explain itself with the real P90 basis, not a flat
    "% tolerance" message — regression test for a bug where get_price_threshold()'s
    'unit_price_stats'/'line_total_stats' method strings never matched the literal
    'stats' this check compared against, so every stats-driven flag showed the generic
    fallback wording (found via a live vetting-engine test)."""
    service_lines = [
        {"line_id": 1, "drug_code": "DRUG001", "service_code": "SVC001", "unit_price": Decimal("1500"), "quantity": Decimal("1")},
    ]
    tariffs = {
        "SVC001": {"approved_price": Decimal("500"), "effective_date": "2026-01-01"},
    }
    drug_stats = {
        "DRUG001": {
            "tariff_price": Decimal("500"),
            "p75_vetted_unit_price": Decimal("550"),
            "p90_vetted_unit_price": Decimal("620"),
        },
    }

    results = check_price_variance(service_lines, tariffs, tolerance_pct=0.0, drug_stats=drug_stats)

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAIL
    assert "historical data" in results[0].reason
    assert "620" in results[0].reason
    assert "tolerance" not in results[0].reason


def test_price_check_missing_price():
    """Line has no price — should QUERY."""
    service_lines = [
        {"line_id": 1, "service_code": "SVC001", "unit_price": None, "quantity": Decimal("1")},
    ]
    tariffs = {
        "SVC001": {"approved_price": Decimal("10000"), "effective_date": "2026-01-01"},
    }

    results = check_price_variance(service_lines, tariffs, tolerance_pct=0.0)

    assert len(results) == 1
    assert results[0].status == CheckStatus.QUERY
    assert results[0].remark_code == "NO_PRICE"
