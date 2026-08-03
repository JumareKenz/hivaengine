"""
Tests for app.services.dhis2_periods.resolve_relative_period — extracted
from nlq.py's private _resolve_dhis2_period as a pure move (Milestone 14,
see /root/.claude/plans/splendid-conjuring-dream.md). Zero test coverage
existed for this logic before this milestone (nlq.py has none at all).
"""

from datetime import datetime

import pytest

from app.services.dhis2_periods import resolve_relative_period


def test_last_year():
    assert resolve_relative_period("LAST_YEAR", now=datetime(2026, 7, 29)) == ["2025"]


def test_this_year():
    assert resolve_relative_period("THIS_YEAR", now=datetime(2026, 7, 29)) == ["2026"]


def test_last_4_quarters_mid_year():
    # July 2026 -> current quarter Q3 -> last 4 quarters ending at Q3 2026
    assert resolve_relative_period("LAST_4_QUARTERS", now=datetime(2026, 7, 29)) == [
        "2025Q4", "2026Q1", "2026Q2", "2026Q3",
    ]


def test_last_4_quarters_wraps_year_boundary_from_q1():
    # January 2026 -> current quarter Q1 -> must wrap into 2025's quarters
    assert resolve_relative_period("LAST_4_QUARTERS", now=datetime(2026, 1, 15)) == [
        "2025Q2", "2025Q3", "2025Q4", "2026Q1",
    ]


def test_this_month():
    assert resolve_relative_period("THIS_MONTH", now=datetime(2026, 7, 29)) == ["202607"]


def test_last_12_months_returns_twelve_entries_ending_this_month():
    result = resolve_relative_period("LAST_12_MONTHS", now=datetime(2026, 7, 29))
    assert len(result) == 12
    assert result[-1] == "202607"


def test_last_6_months_returns_six_entries():
    result = resolve_relative_period("LAST_6_MONTHS", now=datetime(2026, 7, 29))
    assert len(result) == 6


def test_last_3_months_returns_three_entries():
    result = resolve_relative_period("LAST_3_MONTHS", now=datetime(2026, 7, 29))
    assert len(result) == 3


def test_unrecognized_code_defaults_to_last_year():
    assert resolve_relative_period("NOT_A_REAL_CODE", now=datetime(2026, 7, 29)) == ["2025"]


def test_defaults_to_real_current_time_when_now_not_given():
    """No now= override: must track the actual current year, not a fixed one."""
    result = resolve_relative_period("THIS_YEAR")
    assert result == [str(datetime.now().year)]
