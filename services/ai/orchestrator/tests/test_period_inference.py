"""Pure-function tests for reporting-period inference (Hivadox Trend Analysis, Phase 4)."""

from app.core.period_inference import infer_reporting_period


def test_infers_min_and_max_from_a_date_column():
    columns = ["visit_date", "name"]
    rows = [
        {"visit_date": "2026-01-15", "name": "A"},
        {"visit_date": "2026-01-20", "name": "B"},
        {"visit_date": "2026-01-05", "name": "C"},
    ]
    types = {"visit_date": "date", "name": "string"}
    start, end = infer_reporting_period(columns, rows, types)
    assert start.isoformat().startswith("2026-01-05")
    assert end.isoformat().startswith("2026-01-20")


def test_no_date_column_returns_none_none():
    start, end = infer_reporting_period(["name"], [{"name": "A"}], {"name": "string"})
    assert start is None
    assert end is None


def test_date_column_with_no_parseable_values_returns_none_none():
    columns = ["visit_date"]
    rows = [{"visit_date": ""}, {"visit_date": ""}]
    types = {"visit_date": "date"}
    start, end = infer_reporting_period(columns, rows, types)
    assert start is None
    assert end is None


def test_picks_the_first_date_typed_column_when_multiple_exist():
    columns = ["visit_date", "discharge_date"]
    rows = [
        {"visit_date": "2026-02-01", "discharge_date": "2026-03-01"},
    ]
    types = {"visit_date": "date", "discharge_date": "date"}
    start, end = infer_reporting_period(columns, rows, types)
    assert start.isoformat().startswith("2026-02-01")
