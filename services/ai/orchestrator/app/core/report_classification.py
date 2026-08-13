"""
LLM-based report-type and semantic-column-label suggestion for Hivadox's Upload Manager (Phase 1).
Both are genuinely new — confirmed nothing like this existed anywhere in this codebase before.
Orthogonal to `app/core/phi_taxonomy.py`'s PHI classification: that names privacy risk, this names
domain meaning, and a column carries both independently (e.g. semantic_label="Provider Name" AND
classification="direct_identifier" on the same column).

Resilient by design: a failed or malformed LLM call degrades to an honest fallback ("other" /
the column's own name) rather than failing the upload — this is best-effort UX, not something the
rest of the ingestion pipeline depends on for correctness. Follows the same
`get_model_router().chat_with_usage(..., task=TaskType.REASONING)` + `json.loads` convention
`app/fabric/collaboration.py` established for the first LLM-calling capability in this codebase.
"""

from __future__ import annotations

import json
import logging

from app.providers.task_types import TaskType

logger = logging.getLogger(__name__)

REPORT_TYPES = [
    "epic_signal_physician_efficiency",
    "epic_signal_in_basket",
    "epic_signal_documentation",
    "finance",
    "hr_staffing",
    "patient_satisfaction",
    "clinical_kpis",
    "other",
]

_REPORT_TYPE_SYSTEM_PROMPT = (
    "You classify an uploaded healthcare operational data file by its column headers and a small "
    "sample of rows.\n"
    'Respond with ONLY a JSON object, no prose: {"report_type": "<one of: '
    + ", ".join(REPORT_TYPES)
    + '>"}\n'
    'Use "other" honestly whenever the columns do not clearly match one of the other categories — '
    "never force a guess."
)

_SEMANTIC_LABEL_SYSTEM_PROMPT = (
    "You label each column of an uploaded healthcare operational data file with a short, "
    'human-readable name describing what it means (e.g. "Provider Name", "Documentation Time", '
    '"Department").\n'
    "Respond with ONLY a JSON object mapping each given column name to its label, no prose: "
    '{"<column_name>": "<label>", ...}\n'
    "Every column in the input must appear as a key in the output. If a column's meaning is "
    "genuinely unclear from its name and sample values, use its own name unchanged as the label "
    "rather than guessing."
)


_VOCABULARY_SYSTEM_PROMPT = (
    "You look at the columns of an uploaded healthcare operational data file (column headers, "
    "each column's inferred data type, and a small sample of rows) and identify three things:\n"
    "1. Which single column, if any, represents the organizational-unit dimension the data is "
    'broken down by — e.g. a column meaning "Department", "Ward", "Facility", "Unit", or "Clinic". '
    "Not every file has one.\n"
    '2. For each column whose inferred type is "integer" or "float", a short unit of measurement '
    'if one is clearly implied by the column\'s name or values (e.g. "minutes", "%", "NGN", '
    '"count") — omit a column entirely from this map if no unit is clearly implied (a plain count '
    "or an ambiguous number should be omitted, not guessed).\n"
    "3. Which single column, if any, names WHICH measurement each row is about, in a long-format "
    'file where one row = one (entity, metric) pair rather than one column per metric — e.g. a '
    '"Metric"/"Indicator"/"Measure" column whose values are things like "Time in In Basket per '
    'Day" or "Orders with Team Contributions", with the actual number living in a separate, '
    "reused numeric column (often called \"Value\"). Most files are NOT shaped this way — only "
    "answer with a column here when rows genuinely share generic value column(s) across many "
    "different named measurements. null when the file has one column per metric instead (the "
    "normal case).\n"
    "Respond with ONLY a JSON object, no prose:\n"
    '{"org_unit_column": "<one of the given column names, or null>", '
    '"units": {"<numeric column name>": "<unit>", ...}, '
    '"metric_name_column": "<one of the given column names, or null>"}\n'
    "Never invent a column name that wasn't given, and never force an org_unit_column, a unit, or "
    "a metric_name_column when nothing in the columns clearly supports one — null / omission is "
    "the honest answer when genuinely unclear."
)

VALUE_COLUMN_HINTS: frozenset[str] = frozenset({"value", "result", "score", "rate", "measurement"})
"""Deterministic (not LLM) heuristic for which numeric column holds a long-format row's actual
measurement, once `metric_name_column` names WHICH measurement that is. Kept separate from the LLM
call and re-validated regardless of what it suggests — same "LLM proposes a dimension, code
re-checks it against the real, deterministic column facts" pattern org_unit_column already uses
(see app/api/v2/data_uploads.py's re-validation against `is_safe_grouping_column`)."""


def suggest_metric_value_column(columns: list[str], inferred_types: dict[str, str]) -> str | None:
    """Only meaningful once a `metric_name_column` has already been found — picks the numeric
    column that holds each row's actual value. Deliberately conservative: a name-hint match wins
    outright; short of that, EXACTLY one remaining numeric column is accepted (an unambiguous long-
    format file normally has just one — Numerator/Denominator are the components that produced it,
    not the value itself); two or more with no clear hint is genuinely ambiguous, so this returns
    None rather than guessing which one the dashboard should treat as "the" metric."""
    numeric_columns = [c for c in columns if inferred_types.get(c) in ("integer", "float")]
    for column in numeric_columns:
        if column.strip().lower() in VALUE_COLUMN_HINTS:
            return column
    return numeric_columns[0] if len(numeric_columns) == 1 else None


async def suggest_dataset_vocabulary(
    columns: list[str],
    rows: list[dict],
    inferred_types: dict[str, str],
    redact_columns: frozenset[str] = frozenset(),
) -> tuple[str | None, dict[str, str], str | None]:
    """Returns (org_unit_column, {column_name: unit}, metric_name_column) — the machine-suggested
    facts behind the Hivadox dashboard's `src` schema vocabulary object that aren't already covered
    by `suggest_semantic_labels` (which already supplies the human-readable display name for every
    column, including the org-unit column itself and every metric). Same honest-fallback posture as
    the other two functions in this module: (None, {}, None) on any LLM/parse failure, and the
    model is instructed to prefer null/omission over a guess. The caller (app/api/v2/
    data_uploads.py) still re-validates org_unit_column/metric_name_column against the columns'
    actual PHI classification before trusting them — this function only ever sees column *names*,
    never a classification decision."""
    from app.providers.model_router import get_model_router

    types_line = ", ".join(f"{c} ({inferred_types.get(c, 'string')})" for c in columns)
    user_content = (
        f"Columns with inferred types: {types_line}\n\n"
        f"Sample rows:\n{_sample_rows_text(columns, rows, redact_columns)}"
    )
    try:
        router = get_model_router()
        response = await router.chat_with_usage(
            [
                {"role": "system", "content": _VOCABULARY_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            task=TaskType.REASONING,
            temperature=0.0,
        )
        parsed = json.loads(response.content)
        org_unit_column = parsed.get("org_unit_column")
        if org_unit_column not in columns:
            org_unit_column = None
        units_raw = parsed.get("units")
        units = (
            {c: u for c, u in units_raw.items() if c in columns and inferred_types.get(c) in ("integer", "float") and u}
            if isinstance(units_raw, dict)
            else {}
        )
        metric_name_column = parsed.get("metric_name_column")
        if metric_name_column not in columns:
            metric_name_column = None
        return org_unit_column, units, metric_name_column
    except Exception as exc:  # noqa: BLE001 — best-effort; a classification failure must never fail the upload itself
        logger.warning("suggest_dataset_vocabulary failed, falling back to (None, {}, None): %r", exc)
        return None, {}, None


def _sample_rows_text(
    columns: list[str], rows: list[dict], redact_columns: frozenset[str] = frozenset(), limit: int = 5
) -> str:
    """Column *names* always go to the LLM (report-type/semantic-label detection is keyed off
    them), but values from any column in `redact_columns` — anything ADR-011's taxonomy didn't
    classify PASSTHROUGH, i.e. direct/provider identifiers, quasi-identifiers, free text, and the
    fail-closed UNCLASSIFIED default — are masked before this ever leaves the process. Groq (the
    shared provider chain's primary provider — see `shared/llm/client.py`) is confirmed BAA-covered
    as of 2026-07 (see docs/platform/ADR-011 and BACKEND_AUDIT.md §1.7 for the reference), so this
    isn't about an uncovered disclosure — but unlike `apply_column_transform`'s PSEUDONYMIZE this
    still can't reuse a reversible token here (there's no value in tokenizing text that's about to
    be discarded, not stored) — a fixed placeholder is enough since only the column's presence/shape
    matters for report-type and semantic-label detection, not its actual values."""
    sample = rows[:limit]
    lines = [", ".join(columns)]
    for row in sample:
        lines.append(
            ", ".join(
                "[REDACTED]" if c in redact_columns else str(row.get(c, ""))
                for c in columns
            )
        )
    return "\n".join(lines)


async def suggest_report_type(
    columns: list[str], rows: list[dict], redact_columns: frozenset[str] = frozenset()
) -> str:
    """Returns one of REPORT_TYPES. Never raises — falls back to "other" on any LLM/parse failure,
    matching this function's own "never force a guess" instruction to the model itself."""
    from app.providers.model_router import get_model_router

    user_content = f"Columns and sample rows:\n{_sample_rows_text(columns, rows, redact_columns)}"
    try:
        router = get_model_router()
        response = await router.chat_with_usage(
            [
                {"role": "system", "content": _REPORT_TYPE_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            task=TaskType.REASONING,
            temperature=0.0,
        )
        parsed = json.loads(response.content)
        report_type = parsed.get("report_type")
        if report_type in REPORT_TYPES:
            return report_type
        logger.warning("suggest_report_type: LLM returned an unrecognized value %r — falling back to 'other'", report_type)
        return "other"
    except Exception as exc:  # noqa: BLE001 — best-effort; a classification failure must never fail the upload itself
        logger.warning("suggest_report_type failed, falling back to 'other': %r", exc)
        return "other"


async def suggest_semantic_labels(
    columns: list[str], rows: list[dict], redact_columns: frozenset[str] = frozenset()
) -> dict[str, str]:
    """Returns {column_name: label}, exactly one entry per input column — falls back to a column's
    own name for any column missing from the LLM's response, or entirely on any LLM/parse
    failure."""
    from app.providers.model_router import get_model_router

    fallback = {c: c for c in columns}
    user_content = f"Columns and sample rows:\n{_sample_rows_text(columns, rows, redact_columns)}"
    try:
        router = get_model_router()
        response = await router.chat_with_usage(
            [
                {"role": "system", "content": _SEMANTIC_LABEL_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            task=TaskType.REASONING,
            temperature=0.0,
        )
        parsed = json.loads(response.content)
        if not isinstance(parsed, dict):
            raise ValueError(f"expected a JSON object, got {type(parsed)}")
        return {c: (parsed.get(c) or c) for c in columns}
    except Exception as exc:  # noqa: BLE001 — best-effort; a classification failure must never fail the upload itself
        logger.warning("suggest_semantic_labels failed, falling back to column names: %r", exc)
        return fallback
