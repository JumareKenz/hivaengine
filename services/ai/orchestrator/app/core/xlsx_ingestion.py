"""
Pure XLSX parsing for Phase 1 Upload Manager — the CSV-only constraint `csv_ingestion.py`
documented as a disclosed, deferred fast-follow is now closed. Mirrors `csv_ingestion.py`'s exact
contract deliberately: `parse_xlsx(raw) -> (columns, rows)`, every cell value coerced to `str`, so
the existing `infer_column_types`/PHI-classification/validation pipeline downstream is completely
format-agnostic — it never needs to know whether a dataset came from CSV, XLSX, or XML.
"""

from __future__ import annotations

import io

import openpyxl


class XlsxParseError(Exception):
    pass


def parse_xlsx(raw: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Reads the workbook's active (first) sheet. A cell's value is stringified with the same
    "everything is a string, type inference is a separate step" discipline `csv_ingestion.py`
    uses — a `None` cell becomes `""`, a float/int/datetime cell becomes `str(value)` (dates
    round-trip through openpyxl as `datetime` objects, not strings, so this is the one real format
    difference from CSV that needs handling here rather than downstream)."""
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — openpyxl raises several distinct exception types on a corrupt/non-XLSX file
        raise XlsxParseError(f"File is not a valid XLSX workbook: {exc}") from exc

    sheet = workbook.active
    if sheet is None:
        raise XlsxParseError("Workbook has no active sheet.")

    rows_iter = sheet.iter_rows(values_only=True)
    try:
        header_row = next(rows_iter)
    except StopIteration:
        raise XlsxParseError("File has no header row.")

    columns = [str(cell).strip() for cell in header_row if cell is not None and str(cell).strip()]
    if not columns:
        raise XlsxParseError("File's header row has no usable column names.")
    if len(columns) != len(set(columns)):
        raise XlsxParseError("File's header row has duplicate column names.")

    rows: list[dict[str, str]] = []
    for raw_row in rows_iter:
        row: dict[str, str] = {}
        for column, value in zip(columns, raw_row):
            row[column] = "" if value is None else str(value)
        rows.append(row)

    return columns, rows
