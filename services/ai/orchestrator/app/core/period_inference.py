"""
Reporting-period inference for Hivadox Trend Analysis (Phase 4) — when an uploader doesn't supply
`reporting_period_start`/`end` explicitly, infer it from the first date-typed column's min/max
value, using the same real `datetime.strptime` parsing `data_validation.py`'s date validation
already established (not the old regex shape check).

Best-effort, not authoritative: if no column was inferred as "date" (`infer_column_types`), or
every value in it fails to parse, this returns `(None, None)` rather than guessing — a dataset with
no identifiable period is a normal, common case (e.g. a snapshot report with no date column at
all), not an error.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.data_validation import _DATE_FORMATS


def _parse_date(value: str) -> datetime | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def infer_reporting_period(
    columns: list[str], rows: list[dict[str, str]], inferred_types: dict[str, str]
) -> tuple[datetime | None, datetime | None]:
    """Returns (start, end) from the first date-typed column's successfully-parsed values, or
    (None, None) if no date column exists or none of its values parse."""
    date_column = next((c for c in columns if inferred_types.get(c) == "date"), None)
    if date_column is None:
        return None, None

    parsed = [d for d in (_parse_date(row.get(date_column, "").strip()) for row in rows) if d is not None]
    if not parsed:
        return None, None

    return min(parsed), max(parsed)
