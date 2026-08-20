"""
DHIS2 relative-period resolution (DHIS2 Intelligence) — the one canonical place to convert a
relative period keyword (e.g. "LAST_4_QUARTERS") into concrete DHIS2 period
identifiers for the current date.

Extracted from app/api/v1/portal/nlq.py's private _resolve_dhis2_period as a
pure move (Milestone 14, see /root/.claude/plans/splendid-conjuring-dream.md)
— no behavior change to nlq.py, which is this function's only current
caller. dhis2_nl_query.py deliberately does NOT use this: it passes relative
keywords straight to DHIS2's analytics API and lets DHIS2 resolve them
server-side against the current date, a different (also valid) strategy for
that call path. This module exists so any *future* caller that needs local
resolution (like nlq.py's /resolve endpoint, which must show the user
concrete resolved periods before they execute) has one tested, canonical
implementation instead of writing a third one — see Milestone 11's
hardcoded-2024 bug for what happens when this kind of logic drifts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional


def resolve_relative_period(period_code: str, now: Optional[datetime] = None) -> List[str]:
    """
    Convert a relative period code to concrete DHIS2 period identifiers.

    Examples (relative to `now`, or datetime.now() if not given):
    - LAST_YEAR -> ["2025"]
    - LAST_4_QUARTERS -> ["2025Q1", "2025Q2", "2025Q3", "2025Q4"]
    - LAST_12_MONTHS -> ["202501", "202502", ..., "202512"]

    Unrecognized codes default to LAST_YEAR's behavior, matching the
    original nlq.py implementation this was extracted from.
    """
    now = now or datetime.now()
    current_year = now.year
    current_month = now.month
    current_quarter = (current_month - 1) // 3 + 1

    if period_code == "LAST_YEAR":
        return [str(current_year - 1)]

    elif period_code == "THIS_YEAR":
        return [str(current_year)]

    elif period_code == "LAST_4_QUARTERS":
        quarters = []
        for i in range(4):
            q = current_quarter - i
            y = current_year
            if q <= 0:
                q += 4
                y -= 1
            quarters.insert(0, f"{y}Q{q}")
        return quarters

    elif period_code == "LAST_12_MONTHS":
        months = []
        for i in range(12):
            date = now - timedelta(days=30 * i)
            months.insert(0, date.strftime("%Y%m"))
        return months

    elif period_code == "LAST_6_MONTHS":
        months = []
        for i in range(6):
            date = now - timedelta(days=30 * i)
            months.insert(0, date.strftime("%Y%m"))
        return months

    elif period_code == "LAST_3_MONTHS":
        months = []
        for i in range(3):
            date = now - timedelta(days=30 * i)
            months.insert(0, date.strftime("%Y%m"))
        return months

    elif period_code == "LAST_MONTH":
        last_month = now - timedelta(days=30)
        return [last_month.strftime("%Y%m")]

    elif period_code == "THIS_MONTH":
        return [now.strftime("%Y%m")]

    else:
        # Default to last year
        return [str(current_year - 1)]
