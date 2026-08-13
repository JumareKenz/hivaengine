"""
Pure CSV parsing and type inference for Phase B structured-data ingestion. No I/O, no database —
takes raw bytes, returns columns/rows/inferred types. Excel (.xlsx) is NOT supported by this
increment — it would need `openpyxl` as a new dependency (not currently in this service's
requirements), a real packaging change rather than a code-only addition. CSV covers the primary
"spreadsheet export" use case (Excel/Sheets both export to CSV natively); XLSX is a disclosed,
deferred fast-follow, not silently unsupported.
"""

from __future__ import annotations

import csv
import io
import re

MAX_SAMPLE_ROWS_FOR_TYPE_INFERENCE = 50

_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_BOOL_VALUES = {"true", "false", "yes", "no"}


class CsvParseError(Exception):
    pass


def parse_csv(raw: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Decodes and parses CSV bytes into (column_names, rows). Every value is a string — type
    inference is a separate step (`infer_column_types`), kept apart so a caller can inspect the raw
    parsed shape before any type-coercion decision is made."""
    try:
        text = raw.decode("utf-8-sig")  # -sig strips a BOM if present (common from Excel exports)
    except UnicodeDecodeError as exc:
        raise CsvParseError(f"File is not valid UTF-8 text: {exc}") from exc

    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise CsvParseError("File has no header row.")

    columns = [name.strip() for name in reader.fieldnames if name and name.strip()]
    if not columns:
        raise CsvParseError("File's header row has no usable column names.")
    if len(columns) != len(set(columns)):
        raise CsvParseError("File's header row has duplicate column names.")

    rows: list[dict[str, str]] = []
    for row in reader:
        rows.append({k: (v if v is not None else "") for k, v in row.items() if k in columns})

    return columns, rows


def infer_column_types(columns: list[str], rows: list[dict[str, str]]) -> dict[str, str]:
    """One of "string" | "integer" | "float" | "date" | "boolean" per column, sampled from the
    first `MAX_SAMPLE_ROWS_FOR_TYPE_INFERENCE` rows. A column with no non-empty sampled values, or
    any value that doesn't fit one shape consistently, defaults to "string" — the safe, always-
    correct fallback, since every value is already a string at this point.

    "integer" requires every sampled value to be int-shaped; "float" only requires every value to
    be int- OR float-shaped, not uniformly one or the other — a real, common shape in long-format
    exports (Epic Signal's Numerator/Denominator/Value columns hold many different metrics in one
    column, some naturally integer-valued like "5", some naturally decimal like "42.566644") is
    fully numeric but never purely one regex shape. Requiring strict uniformity used to fall this
    case through to "string", which meant a genuinely numeric measurement column silently missed
    `app/api/v2/data_uploads.py`'s numeric-UNCLASSIFIED-is-PASSTHROUGH override and got needlessly
    pseudonymized — first found live, on a real ~150k-row Epic Signal upload, not in a test."""
    sample = rows[:MAX_SAMPLE_ROWS_FOR_TYPE_INFERENCE]
    types: dict[str, str] = {}

    for column in columns:
        values = [row.get(column, "").strip() for row in sample]
        non_empty = [v for v in values if v]
        if not non_empty:
            types[column] = "string"
            continue

        if all(v.lower() in _BOOL_VALUES for v in non_empty):
            types[column] = "boolean"
        elif all(_INT_RE.match(v) for v in non_empty):
            types[column] = "integer"
        elif all(_INT_RE.match(v) or _FLOAT_RE.match(v) for v in non_empty):
            types[column] = "float"
        elif all(_DATE_RE.match(v) for v in non_empty):
            types[column] = "date"
        else:
            types[column] = "string"

    return types
