"""
Semantic Mapping Engine — auto-generates semantic maps from raw schema.

Calls Groq with temperature=0.0 to infer business meaning from physical
signals (column names, types, FK relationships, row counts). Applies
structural confidence adjustments before and after the LLM call.

Domain-agnostic: no hardcoded industry, geography, or sector assumptions.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.services.schema_sage.models import (
    ColumnMapEntry,
    OnboardPayload,
    RawColumn,
    RawTable,
    SemanticMapEntry,
)

logger = logging.getLogger("hiva.sage.mapping_engine")

# Confidence adjustments applied to Groq output ────────────────────────────────
_HIGH_CONF_PATTERNS = [
    r"_at$", r"_date$", r"_time$",          # timestamps
    r"^id$", r"_id$",                        # identifiers
    r"^(name|email|phone|status|type|code|amount|count|total|created|updated)$",
]
_LOW_CONF_PATTERNS = [
    r"^[a-z]$",        # single letter
    r"^\w{1,2}\d+$",   # f1, c12
    r"^col\d+$",       # col1, col23
    r"^field\d+$",     # field1
]
_PII_PATTERNS = [
    r"(name|email|phone|mobile|address|dob|birth|gender|sex|"
    r"nin|ssn|passport|national.*id|tax.*id|mrn|patient.*id|"
    r"ip_?addr|location|latitude|longitude)",
]

_BATCH_SIZE = 3   # tables per Groq call (kept small for wide tables)


def _adjust_confidence(col_name: str, raw_score: float) -> float:
    """Apply structural heuristics to the raw LLM confidence score."""
    name_lower = col_name.lower()
    for pat in _HIGH_CONF_PATTERNS:
        if re.search(pat, name_lower):
            raw_score = min(1.0, raw_score + 0.15)
            break
    for pat in _LOW_CONF_PATTERNS:
        if re.search(pat, name_lower):
            raw_score = max(0.0, raw_score - 0.30)
            break
    return round(raw_score, 3)


def _is_pii_candidate(col_name: str, confidence: float) -> bool:
    """PII flagging based on column name patterns only.

    Low confidence is handled separately by `needs_review` — using it
    to blanket-flag PII causes 97 %+ false positives and empties out
    the column context the LLM needs for SQL generation.
    """
    name_lower = col_name.lower()
    for pat in _PII_PATTERNS:
        if re.search(pat, name_lower):
            return True
    return False


def _build_table_prompt(tables: List[RawTable], db_type: str) -> str:
    """Build the user prompt for a batch of tables."""
    parts: List[str] = [
        f"Database type: {db_type}",
        "",
        "Analyze these tables and return a JSON array of SemanticMapEntry objects.",
        "Infer meaning purely from physical signals. No domain assumptions.",
        "",
    ]
    for tbl in tables:
        row_hint = f"~{tbl.effective_row_count:,} rows" if tbl.effective_row_count else "row count unknown"
        parts.append(f"TABLE: {tbl.name} ({row_hint})")

        # FK lookup for annotations
        fk_map: Dict[str, str] = {}
        for fk in tbl.foreign_keys:
            fk_map[fk.column] = f"{fk.ref_table}.{fk.ref_column}"

        for col in tbl.columns:
            pk = " [PK]" if col.is_primary_key or col.key in ("PRI", "p") else ""
            fk_ref = f" [FK→{fk_map[col.name]}]" if col.name in fk_map else ""
            null = "" if col.nullable else " NOT NULL"
            parts.append(f"  {col.name}: {col.type}{null}{pk}{fk_ref}")

        if tbl.foreign_keys:
            fk_list = ", ".join(f"{fk.column}→{fk.ref_table}" for fk in tbl.foreign_keys)
            parts.append(f"  Foreign keys: {fk_list}")
        parts.append("")

    parts.append(
        'Return JSON array. Each element:\n'
        '{\n'
        '  "physical_table": "...",\n'
        '  "logical_entity": "Human-readable entity name",\n'
        '  "description": "1-2 sentence description of what this table stores",\n'
        '  "domain_tags": ["tag1", "tag2"],\n'
        '  "example_questions": ["Q1?", "Q2?", "Q3?"],\n'
        '  "columns": [\n'
        '    {\n'
        '      "physical_column": "...",\n'
        '      "logical_name": "snake_case_name",\n'
        '      "business_label": "Human Readable Label",\n'
        '      "description": "What this column stores",\n'
        '      "data_type": "...",\n'
        '      "unit": null or "USD/NGN/kg/etc",\n'
        '      "is_pii": false,\n'
        '      "is_metric": false,\n'
        '      "confidence_score": 0.0-1.0\n'
        '    }\n'
        '  ]\n'
        '}'
    )
    return "\n".join(parts)


_SYSTEM_PROMPT = (
    "You are a database schema analyst. Your job is to infer business meaning "
    "from physical database schema signals only.\n\n"
    "Rules:\n"
    "1. Do NOT assume any industry, geography, or sector.\n"
    "2. Infer meaning from: column names, data types, FK relationships, row counts.\n"
    "3. Confidence 1.0 = unambiguous (e.g. created_at), 0.7 = reasonable inference, "
    "0.5 = educated guess, 0.3 = significant ambiguity, 0.0 = fully opaque.\n"
    "4. PII rule: be conservative — mark is_pii=true if personal identification is "
    "even remotely possible.\n"
    "5. Return ONLY a valid JSON array. No prose, no markdown fences.\n"
    "6. Every table in the input must have exactly one entry in the output array."
)


async def _call_groq_for_mappings(
    tables: List[RawTable],
    db_type: str,
) -> List[Dict[str, Any]]:
    """Call Groq and parse the JSON response. Returns raw dict list."""
    from app.services.groq_client import groq_client

    user_prompt = _build_table_prompt(tables, db_type)
    try:
        raw = await groq_client.generate(
            prompt=user_prompt,
            system_prompt=_SYSTEM_PROMPT,
            temperature=0.0,
            max_tokens=8000,
        )
    except Exception as exc:
        logger.warning("Groq call failed for mapping batch: %s", exc)
        return []

    # Strip markdown fences
    clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()

    # Sometimes the LLM wraps a single object in an object; ensure array
    if clean.startswith("{"):
        clean = f"[{clean}]"

    try:
        return json.loads(clean)
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed to parse Groq mapping response: %s — raw: %.200s", exc, clean)
        return []


def _parse_groq_entry(
    raw: Dict[str, Any],
    tbl: RawTable,
) -> SemanticMapEntry:
    """Convert a raw Groq response dict into a typed SemanticMapEntry."""
    columns: List[ColumnMapEntry] = []
    raw_cols = raw.get("columns") or []
    raw_cols_by_name = {c.get("physical_column", ""): c for c in raw_cols if isinstance(c, dict)}

    for col in tbl.columns:
        rc = raw_cols_by_name.get(col.name, {})
        raw_score = float(rc.get("confidence_score", 0.5))
        adj_score = _adjust_confidence(col.name, raw_score)
        # Trust Groq's is_pii when present; fall back to name-pattern heuristic
        groq_pii = rc.get("is_pii")
        pii = groq_pii if groq_pii is not None else _is_pii_candidate(col.name, adj_score)
        # Always override to True when name clearly matches a PII pattern
        pii = pii or _is_pii_candidate(col.name, adj_score)

        columns.append(ColumnMapEntry(
            physical_column=col.name,
            logical_name=rc.get("logical_name") or col.name,
            business_label=rc.get("business_label") or col.name.replace("_", " ").title(),
            description=rc.get("description") or "",
            data_type=rc.get("data_type") or col.type,
            unit=rc.get("unit"),
            is_pii=bool(pii),
            is_metric=bool(rc.get("is_metric", False)),
            confidence_score=adj_score,
            needs_review=adj_score < 0.6,
        ))

    entry = SemanticMapEntry(
        physical_table=tbl.name,
        logical_entity=raw.get("logical_entity") or tbl.name.replace("_", " ").title(),
        description=raw.get("description") or "",
        domain_tags=raw.get("domain_tags") or [],
        example_questions=raw.get("example_questions") or [],
        onboarding_status="auto_mapped",
        columns=columns,
    )
    return entry


def _fallback_entry(tbl: RawTable) -> SemanticMapEntry:
    """Minimal fallback when Groq fails — uses physical names as labels with low confidence."""
    columns = [
        ColumnMapEntry(
            physical_column=col.name,
            logical_name=col.name,
            business_label=col.name.replace("_", " ").title(),
            description="",
            data_type=col.type,
            is_pii=_is_pii_candidate(col.name, 0.3),
            confidence_score=0.3,
            needs_review=True,
        )
        for col in tbl.columns
    ]
    return SemanticMapEntry(
        physical_table=tbl.name,
        logical_entity=tbl.name.replace("_", " ").title(),
        description="",
        onboarding_status="auto_mapped",
        columns=columns,
    )


async def auto_map_schema(
    payload: OnboardPayload,
    platform_pool,
) -> Tuple[List[SemanticMapEntry], int]:
    """
    Auto-map a full schema. Returns (entries, low_confidence_count).

    Processes tables in batches of BATCH_SIZE. Falls back to minimal
    physical-name entries when Groq fails for a batch.
    """
    tables = payload.raw_schema.tables
    entries: List[SemanticMapEntry] = []
    low_confidence = 0

    for i in range(0, len(tables), _BATCH_SIZE):
        batch = tables[i: i + _BATCH_SIZE]
        raw_results = await _call_groq_for_mappings(batch, payload.db_type)

        # Align Groq results to batch order by physical_table name
        result_map = {r.get("physical_table", ""): r for r in raw_results if isinstance(r, dict)}

        for tbl in batch:
            raw = result_map.get(tbl.name)
            entry = _parse_groq_entry(raw, tbl) if raw else _fallback_entry(tbl)
            entries.append(entry)
            if any(c.needs_review for c in entry.columns):
                low_confidence += 1

    return entries, low_confidence


async def persist_mappings(
    entries: List[SemanticMapEntry],
    connection_id: str,
    org_id: str,
    platform_pool,
) -> Dict[str, str]:
    """
    Upsert semantic_mappings + column_mappings into PostgreSQL.
    Returns {physical_table: mapping_id} for use by Qdrant embedding.
    """
    mapping_ids: Dict[str, str] = {}
    now = datetime.now(timezone.utc)

    async with platform_pool.acquire() as db:
        for entry in entries:
            mid = uuid.uuid4()

            # Upsert table-level mapping
            existing = await db.fetchrow(
                "SELECT id FROM sage_semantic_mappings "
                "WHERE connection_id = $1 AND physical_table = $2",
                connection_id, entry.physical_table,
            )
            if existing:
                mid = existing["id"]  # already a uuid.UUID from asyncpg
                await db.execute(
                    """
                    UPDATE sage_semantic_mappings SET
                        logical_entity = $1,
                        description = $2,
                        domain_tags = $3::jsonb,
                        example_questions = $4::jsonb,
                        onboarding_status = $5,
                        updated_at = $6
                    WHERE id = $7
                    """,
                    entry.logical_entity, entry.description,
                    json.dumps(entry.domain_tags),
                    json.dumps(entry.example_questions),
                    entry.onboarding_status,
                    now, mid,
                )
            else:
                await db.execute(
                    """
                    INSERT INTO sage_semantic_mappings
                        (id, connection_id, org_id, physical_table, logical_entity,
                         description, domain_tags, example_questions, onboarding_status,
                         created_at, updated_at)
                    VALUES ($1::uuid,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9,$10,$10)
                    ON CONFLICT (connection_id, physical_table) DO UPDATE SET
                        logical_entity = EXCLUDED.logical_entity,
                        description = EXCLUDED.description,
                        domain_tags = EXCLUDED.domain_tags,
                        example_questions = EXCLUDED.example_questions,
                        onboarding_status = EXCLUDED.onboarding_status,
                        updated_at = NOW()
                    """,
                    str(mid), connection_id, org_id,
                    entry.physical_table, entry.logical_entity,
                    entry.description,
                    json.dumps(entry.domain_tags),
                    json.dumps(entry.example_questions),
                    entry.onboarding_status, now,
                )

            mapping_ids[entry.physical_table] = str(mid)

            # Upsert column-level mappings
            for col in entry.columns:
                await db.execute(
                    """
                    INSERT INTO sage_column_mappings
                        (id, mapping_id, connection_id, org_id, physical_column,
                         logical_name, business_label, description, data_type, unit,
                         is_pii, is_metric, confidence_score, needs_review,
                         created_at, updated_at)
                    VALUES ($1::uuid,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$15)
                    ON CONFLICT (connection_id, mapping_id, physical_column) DO UPDATE SET
                        logical_name = EXCLUDED.logical_name,
                        business_label = EXCLUDED.business_label,
                        description = EXCLUDED.description,
                        data_type = EXCLUDED.data_type,
                        unit = EXCLUDED.unit,
                        is_pii = EXCLUDED.is_pii,
                        is_metric = EXCLUDED.is_metric,
                        confidence_score = EXCLUDED.confidence_score,
                        needs_review = EXCLUDED.needs_review,
                        updated_at = NOW()
                    """,
                    str(uuid.uuid4()), mid, connection_id, org_id,
                    col.physical_column, col.logical_name, col.business_label,
                    col.description, col.data_type, col.unit,
                    col.is_pii, col.is_metric, col.confidence_score, col.needs_review,
                    now,
                )

    logger.info(
        "Persisted %d semantic mappings for conn_id=%s org_id=%s",
        len(entries), connection_id, org_id,
    )
    return mapping_ids
