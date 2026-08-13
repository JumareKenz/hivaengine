"""
Real upload validation for Hivadox's Upload Manager (Phase 1) — closes gaps confirmed absent in
Phase B's original single-request pipeline: duplicate detection used a non-cryptographic,
never-actually-compared hash (`str(hash(raw))`); date "validation" was a regex shape check that
accepted "9999-99-99"; and there was no categorical-value normalization at all.

All three are surfaced as warnings in the upload response, never silent corrections or hard
blocks — a hospital may legitimately re-upload a corrected file (duplicate), a genuinely malformed
date needs a human to look at the source file (not a guessed fix), and department-name variants
need a human's confirmation before being merged (categorical normalization is a suggestion, not a
rewrite).
"""

from __future__ import annotations

import difflib
import hashlib
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.structured_dataset import StructuredDataset, StructuredDatasetRow

_DATE_FORMATS = ["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y", "%d/%m/%Y"]
_MAX_SAMPLE_VALUES_PER_COLUMN = 500
# A column counts as "categorical" if its distinct values are under this fraction of its row
# count — skips free-text and ID-like columns, where fuzzy-matching would be noise, not signal.
_CATEGORICAL_MAX_DISTINCT_RATIO = 0.2
_FUZZY_MATCH_THRESHOLD = 0.82  # difflib ratio — close enough to suggest, not so close it's basically identical


def compute_content_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


async def find_duplicate_dataset(
    session: AsyncSession, tenant_id: uuid.UUID, content_hash: str
) -> StructuredDataset | None:
    """Real, content-addressed duplicate check — replaces the previous placeholder, which stored
    Python's non-persistent `hash()` and (confirmed by grep) was never actually compared anywhere."""
    result = await session.execute(
        select(StructuredDataset)
        .where(StructuredDataset.tenant_id == tenant_id, StructuredDataset.file_hash == content_hash)
        .limit(1)
    )
    return result.scalar_one_or_none()


def _parses_as_date(value: str) -> bool:
    for fmt in _DATE_FORMATS:
        try:
            datetime.strptime(value, fmt)
            return True
        except ValueError:
            continue
    return False


def validate_dates(
    columns: list[str], rows: list[dict[str, str]], inferred_types: dict[str, str]
) -> dict[str, list[dict]]:
    """For every column inferred as "date", actually parses each value — replacing the previous
    regex shape check (`\\d{4}-\\d{2}-\\d{2}`), which accepted nonsense like "9999-99-99". Returns
    `{column: [{"row_index", "value"}]}` for columns with at least one row that fails real
    parsing; values are never silently coerced or dropped."""
    issues: dict[str, list[dict]] = {}
    for column in columns:
        if inferred_types.get(column) != "date":
            continue
        bad_rows = []
        for index, row in enumerate(rows):
            value = row.get(column, "").strip()
            if not value:
                continue
            if not _parses_as_date(value):
                bad_rows.append({"row_index": index, "value": value})
        if bad_rows:
            issues[column] = bad_rows
    return issues


async def _prior_distinct_values(session: AsyncSession, tenant_id: uuid.UUID, column: str) -> list[str]:
    """Distinct values ever seen for this tenant+column across prior uploads, bounded — a live
    query rather than a separate canonical-value table, since this is fully derivable from data
    that already exists and has no independent lifecycle of its own."""
    result = await session.execute(
        select(StructuredDatasetRow.row_data[column].astext)
        .join(StructuredDataset, StructuredDataset.dataset_id == StructuredDatasetRow.dataset_id)
        .where(StructuredDataset.tenant_id == tenant_id)
        .distinct()
        .limit(_MAX_SAMPLE_VALUES_PER_COLUMN)
    )
    return [v for v in result.scalars().all() if v]


def _is_prefix_abbreviation(a: str, b: str) -> bool:
    """Catches the common real-world department-name abbreviation pattern this feature was
    specifically asked to handle ("Emerg Med" -> "Emergency Medicine", "Cardio" -> "Cardiology")
    that pure character-sequence similarity misses or under/over-scores — tested directly:
    difflib's SequenceMatcher rates "Emerg Med"/"Emergency Medicine" at only 0.667 (below any
    threshold that wouldn't also false-positive-match genuinely different short department names
    like "Cardiology"/"Neurology" at 0.632). Requires equal word counts, each word in one string a
    case-insensitive prefix (>=3 chars, to avoid noise) of the corresponding word in the other.

    Does NOT attempt acronym/initialism expansion ("ER" -> "Emergency Medicine", "Peds" ->
    "Pediatrics", where the short form isn't a literal prefix) — that needs a curated medical-
    acronym dictionary to do without a high false-positive rate on short strings, and a wrong
    "these are the same" suggestion is worse than missing the match. Disclosed gap, not guessed
    at."""
    words_a = a.lower().split()
    words_b = b.lower().split()
    if not words_a or not words_b or len(words_a) != len(words_b):
        return False
    for wa, wb in zip(words_a, words_b):
        shorter, longer = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
        if len(shorter) < 3 or not longer.startswith(shorter):
            return False
    return True


async def suggest_categorical_normalizations(
    session: AsyncSession, tenant_id: uuid.UUID, columns: list[str], rows: list[dict[str, str]]
) -> dict[str, dict[str, str]]:
    """Best-effort fuzzy matching against this tenant's own prior uploads for the same column
    name — flags a likely variant of an already-seen value using two signals: difflib character-
    ratio (catches typos/case/spacing differences) OR `_is_prefix_abbreviation` (catches
    abbreviations like "Emerg Med" -> "Emergency Medicine"). A suggestion only: nothing is
    rewritten here, the caller surfaces this as a warning for the uploader to confirm."""
    suggestions: dict[str, dict[str, str]] = {}

    for column in columns:
        values = [v for v in (row.get(column, "").strip() for row in rows) if v]
        if not values:
            continue
        distinct_values = set(values)
        if len(distinct_values) / len(values) > _CATEGORICAL_MAX_DISTINCT_RATIO or len(distinct_values) < 2:
            continue  # doesn't look categorical — too many distinct values, or trivially uniform

        canonical_values = await _prior_distinct_values(session, tenant_id, column)
        if not canonical_values:
            continue

        column_suggestions: dict[str, str] = {}
        for value in distinct_values:
            if value in canonical_values:
                continue
            close = difflib.get_close_matches(value, canonical_values, n=1, cutoff=_FUZZY_MATCH_THRESHOLD)
            if close:
                column_suggestions[value] = close[0]
                continue
            abbreviation_match = next(
                (c for c in canonical_values if _is_prefix_abbreviation(value, c)), None
            )
            if abbreviation_match:
                column_suggestions[value] = abbreviation_match
        if column_suggestions:
            suggestions[column] = column_suggestions

    return suggestions
