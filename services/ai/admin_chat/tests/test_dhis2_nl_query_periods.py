"""
Tests for Dhis2NaturalLanguageQuery's period parsing — dhis2_nl_query.py had
zero test coverage before this (Milestone 11, see
/root/.claude/plans/splendid-conjuring-dream.md).

Focused specifically on the bare "q1".."q4" resolution bug: PERIOD_PATTERNS
used to hardcode these to "2024Qn", so a query like "malaria cases in Q1"
silently returned 2024 data no matter what year it was actually asked in.
Fixed to resolve against the current year (matching how DHIS2's own
relative-period keywords like THIS_YEAR behave, and how nlq.py's parallel
_resolve_dhis2_period already did it correctly).
"""

from datetime import datetime
from unittest.mock import patch

import pytest

from app.services.dhis2_nl_query import (
    Dhis2NaturalLanguageQuery,
    _resolve_bare_quarter_period,
)


@pytest.fixture
def parser():
    """_parse_question is a pure method — no need to construct real cache/analytics deps."""
    return Dhis2NaturalLanguageQuery.__new__(Dhis2NaturalLanguageQuery)


def test_resolve_bare_quarter_period_uses_given_year():
    assert _resolve_bare_quarter_period(1, now=datetime(2026, 5, 1)) == "2026Q1"
    assert _resolve_bare_quarter_period(4, now=datetime(2031, 1, 1)) == "2031Q4"


def test_resolve_bare_quarter_period_defaults_to_current_year():
    with patch("app.services.dhis2_nl_query.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2029, 3, 1)
        assert _resolve_bare_quarter_period(2) == "2029Q2"


@pytest.mark.parametrize("quarter_word,quarter_num", [("q1", 1), ("q2", 2), ("q3", 3), ("q4", 4)])
def test_parse_question_resolves_bare_quarter_to_current_year(parser, quarter_word, quarter_num):
    """Regression guard for the hardcoded-2024 bug: 'malaria cases in q1' must
    resolve to *this* year's quarter, not a fixed year baked into the code."""
    with patch("app.services.dhis2_nl_query.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2027, 6, 1)
        parsed = parser._parse_question(f"malaria cases in {quarter_word}")

    assert parsed["periods"] == [f"2027Q{quarter_num}"]


def test_parse_question_bare_quarter_tracks_real_current_year(parser):
    """Without mocking datetime at all, the resolved period must match
    whatever year the test actually runs in — proves there's no leftover
    hardcoded year anywhere in the path."""
    parsed = parser._parse_question("show me q3 data")
    current_year = datetime.now().year
    assert parsed["periods"] == [f"{current_year}Q3"]


def test_parse_question_relative_period_keywords_unaffected(parser):
    """The DHIS2 relative-period keywords (resolved server-side by DHIS2, not
    locally) must still map through untouched by this fix."""
    parsed = parser._parse_question("show me data for last quarter")
    assert parsed["periods"] == ["LAST_QUARTER"]

    parsed = parser._parse_question("show me data for this year")
    assert parsed["periods"] == ["THIS_YEAR"]


def test_parse_question_no_period_mentioned_yields_empty_periods(parser):
    parsed = parser._parse_question("show me malaria cases")
    assert parsed["periods"] == []
