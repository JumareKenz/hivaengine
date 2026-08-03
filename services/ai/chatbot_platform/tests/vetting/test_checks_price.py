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
