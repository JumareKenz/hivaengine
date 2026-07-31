"""
CSV rendering — the one format in this family with no upstream equivalent anywhere in the
codebase (admin_chat's export.py serves PDF and PPTX only). Phase 2's own requirement list asks
for CSV support, and there is nothing to reuse: this is deterministic stdlib serialization of the
exact same (columns, rows) shape the PDF/PPTX routes accept, kept honest by being exactly that —
no formatting choices, no escaping surprises beyond what `csv.DictWriter` already handles.
"""

import csv
import io
from typing import Any


def render_csv(columns: list[str], data: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in data:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue().encode("utf-8")
