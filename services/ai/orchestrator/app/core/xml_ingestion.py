"""
Pure XML parsing for Phase 1 Upload Manager. Included day one per an explicit product decision,
despite there being no standard tabular XML schema to target — unlike CSV/XLSX, which are
unambiguously row/column shaped, arbitrary XML has no single agreed "this is the row" convention.

Parsed with `defusedxml`, not stdlib `xml.etree.ElementTree` — parsing untrusted uploaded XML with
the stdlib parser is a real XXE (XML external entity) risk on a platform that already treats
file-upload security seriously (PHI redaction, encryption at rest); defusedxml disables external
entity resolution by default.

Flattening is a **generic, best-effort heuristic**, not a per-report-type template: the "record"
element is whichever (parent, tag) pair has the most same-tag siblings anywhere in the document —
the same approach common XML-to-CSV flattening tools use. It has no knowledge of what a specific
hospital export's schema looks like. Disclosed explicitly, not hidden: real hospital XML exports
may need a per-format template fast-follow once actual samples are seen; this only handles the
common "repeated record element" shape.
"""

from __future__ import annotations

from collections import defaultdict

import defusedxml.ElementTree as DET


class XmlParseError(Exception):
    pass


def _local_tag(tag: str) -> str:
    """Strips an XML namespace URI from a tag like '{http://ns}Row' -> 'Row'."""
    return tag.split("}", 1)[1] if "}" in tag else tag


def _find_record_elements(root) -> list:
    """See module docstring for the heuristic. Returns the single most-repeated sibling group in
    the document, or an empty list if nothing repeats (a flat, single-record XML file — not
    supported by this generic flattener)."""
    sibling_groups: dict[tuple, list] = {}
    for parent in root.iter():
        children_by_tag: dict[str, list] = defaultdict(list)
        for child in parent:
            children_by_tag[_local_tag(child.tag)].append(child)
        for tag, children in children_by_tag.items():
            if len(children) > 1:
                sibling_groups[(parent, tag)] = children

    if not sibling_groups:
        return []

    best_key = max(sibling_groups, key=lambda k: len(sibling_groups[k]))
    return sibling_groups[best_key]


def parse_xml(raw: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Same (columns, rows) contract as `csv_ingestion.parse_csv`/`xlsx_ingestion.parse_xlsx` —
    every value a string, type inference is a separate downstream step. A "row" is one record
    element; its attributes and its direct children's text content are merged into one dict
    (covers both attribute-shaped and element-shaped XML without needing to know which style a
    given export uses)."""
    try:
        root = DET.fromstring(raw)
    except Exception as exc:  # noqa: BLE001 — defusedxml raises several distinct exception types on malformed/malicious XML
        raise XmlParseError(f"File is not valid XML: {exc}") from exc

    records = _find_record_elements(root)
    if not records:
        raise XmlParseError(
            "Could not find a repeated record element in this XML — the generic flattener needs "
            "at least two sibling elements sharing the same tag to treat as rows."
        )

    columns_seen: list[str] = []
    columns_set: set[str] = set()
    raw_rows: list[dict[str, str]] = []

    for record in records:
        row: dict[str, str] = {}
        for name, value in record.attrib.items():
            row[name] = value
        for child in record:
            row[_local_tag(child.tag)] = (child.text or "").strip()
        if not row and record.text and record.text.strip():
            row["value"] = record.text.strip()

        for key in row:
            if key not in columns_set:
                columns_set.add(key)
                columns_seen.append(key)
        raw_rows.append(row)

    if not columns_seen:
        raise XmlParseError("Record elements were found but none had any attributes or child text to use as columns.")

    rows = [{col: row.get(col, "") for col in columns_seen} for row in raw_rows]
    return columns_seen, rows
