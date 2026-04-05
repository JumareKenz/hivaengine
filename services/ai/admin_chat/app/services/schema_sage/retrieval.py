"""
Hybrid Retrieval System — retrieves semantically relevant schema context at query time.

Pipeline:
  1. Qdrant semantic search (top-K table hits)
  2. Keyword + glossary expansion
  3. FK relationship traversal (up to 2 hops)
  4. Few-shot example selection
  5. Context assembly → SageContext

Falls back to fallback_mode=True (raw schema) when:
  - Qdrant unavailable
  - Collection does not exist
  - All scores below MIN_CONFIDENCE threshold
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Set

from app.services.schema_sage.models import (
    FewShotExample,
    GlossaryEntry,
    RelevantColumn,
    RelevantTable,
    SageContext,
)

logger = logging.getLogger("hiva.sage.retrieval")

MIN_CONFIDENCE = 0.40   # below this → fallback_mode=True
TOP_K_TABLES = 5        # max tables in context after dedup


async def _fetch_column_mappings(
    connection_id: str,
    table_names: List[str],
    platform_pool,
) -> Dict[str, List[Dict[str, Any]]]:
    """Return {physical_table: [column_row, ...]} for the given tables."""
    if not table_names or not platform_pool:
        return {}
    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT cm.physical_column, cm.logical_name, cm.business_label,
                       cm.description, cm.data_type, cm.unit,
                       cm.is_pii, cm.is_metric, cm.confidence_score,
                       sm.physical_table
                FROM sage_column_mappings cm
                JOIN sage_semantic_mappings sm ON sm.id = cm.mapping_id
                WHERE cm.connection_id = $1
                  AND sm.physical_table = ANY($2::text[])
                  AND cm.is_active = TRUE
                ORDER BY sm.physical_table, cm.confidence_score DESC
                """,
                connection_id, table_names,
            )
        result: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            tbl = r["physical_table"]
            result.setdefault(tbl, []).append(dict(r))
        return result
    except Exception as exc:
        logger.debug("Column fetch failed: %s", exc)
        return {}


async def _fetch_glossary_matches(
    connection_id: str,
    org_id: str,
    query: str,
    platform_pool,
) -> List[GlossaryEntry]:
    """Keyword-match query terms against the business glossary."""
    if not platform_pool:
        return []
    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT term, definition, physical_mapping, synonyms
                FROM sage_business_glossary
                WHERE connection_id = $1 AND org_id = $2
                """,
                connection_id, org_id,
            )

        query_lower = query.lower()
        matches: List[GlossaryEntry] = []
        for r in rows:
            term = r["term"].lower()
            synonyms = r["synonyms"] or []
            if term in query_lower or any(s.lower() in query_lower for s in synonyms):
                matches.append(GlossaryEntry(
                    term=r["term"],
                    definition=r["definition"],
                    physical_mapping=r["physical_mapping"],
                    synonyms=synonyms,
                ))
        return matches
    except Exception as exc:
        logger.debug("Glossary fetch failed: %s", exc)
        return []


async def _fetch_table_rows(
    connection_id: str,
    table_names: List[str],
    platform_pool,
) -> List[Dict[str, Any]]:
    """Load sage_semantic_mappings rows for given table names."""
    if not table_names or not platform_pool:
        return []
    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT physical_table, logical_entity, description, domain_tags,
                       onboarding_status
                FROM sage_semantic_mappings
                WHERE connection_id = $1
                  AND physical_table = ANY($2::text[])
                  AND is_active = TRUE
                """,
                connection_id, table_names,
            )
        return [dict(r) for r in rows]
    except Exception as exc:
        logger.debug("Table row fetch failed: %s", exc)
        return []


def _extract_fk_neighbors(
    table_names: List[str],
    raw_schema: Optional[Dict[str, Any]],
    max_hops: int = 1,
) -> List[str]:
    """Traverse FK graph to find related tables (up to max_hops hops)."""
    if not raw_schema:
        return []

    # Build FK adjacency from raw schema
    fk_adj: Dict[str, Set[str]] = {}
    for tbl in raw_schema.get("tables", []):
        tbl_name = tbl.get("name", "")
        for fk in tbl.get("foreign_keys", []):
            ref = fk.get("ref_table") or fk.get("referenced_table", "")
            if ref:
                fk_adj.setdefault(tbl_name, set()).add(ref)
                fk_adj.setdefault(ref, set()).add(tbl_name)

    visited = set(table_names)
    frontier = set(table_names)
    for _ in range(max_hops):
        new_frontier: Set[str] = set()
        for tbl in frontier:
            for neighbor in fk_adj.get(tbl, set()):
                if neighbor not in visited:
                    new_frontier.add(neighbor)
                    visited.add(neighbor)
        frontier = new_frontier

    return [t for t in visited if t not in table_names]


async def get_context(
    connection_id: str,
    org_id: str,
    query: str,
    platform_pool,
    raw_schema: Optional[Dict[str, Any]] = None,
    top_k: int = 10,
) -> SageContext:
    """
    Full hybrid retrieval pipeline.

    Returns SageContext with fallback_mode=True if Sage is unavailable
    or retrieval confidence is too low.
    """
    try:
        from app.services.schema_sage import qdrant_store
    except ImportError:
        return SageContext(fallback_mode=True)

    # ── Step 1: Semantic search ────────────────────────────────────────────────
    hits = []
    try:
        hits = qdrant_store.search_tables(
            org_id=org_id,
            connection_id=connection_id,
            query=query,
            top_k=top_k,
        )
    except Exception as exc:
        logger.info("Qdrant search unavailable: %s", type(exc).__name__)
        return SageContext(fallback_mode=True)

    if not hits:
        return SageContext(fallback_mode=True)

    max_score = max(h.get("score", 0.0) for h in hits)
    if max_score < MIN_CONFIDENCE:
        logger.debug(
            "Retrieval confidence %.3f < %.3f — fallback mode for conn=%s",
            max_score, MIN_CONFIDENCE, connection_id,
        )
        return SageContext(fallback_mode=True, sage_confidence=max_score)

    # ── Step 2: Dedup by table, take top K unique tables ──────────────────────
    seen_tables: Dict[str, float] = {}
    for h in hits:
        tbl = h.get("physical_table", "")
        if tbl and tbl not in seen_tables:
            seen_tables[tbl] = h.get("score", 0.0)
        if len(seen_tables) >= TOP_K_TABLES:
            break

    matched_tables = list(seen_tables.keys())

    # ── Step 3: Glossary expansion ────────────────────────────────────────────
    glossary_entries = await _fetch_glossary_matches(connection_id, org_id, query, platform_pool)

    # Add tables explicitly referenced by glossary physical_mapping
    for ge in glossary_entries:
        pm = ge.physical_mapping
        extra_table = None
        if isinstance(pm, dict):
            extra_table = pm.get("table")
        elif isinstance(pm, list) and pm:
            extra_table = pm[0].get("table") if isinstance(pm[0], dict) else None
        if extra_table and extra_table not in matched_tables and len(matched_tables) < 8:
            matched_tables.append(extra_table)

    # ── Step 4: FK traversal (1 hop) ─────────────────────────────────────────
    fk_neighbors = _extract_fk_neighbors(matched_tables, raw_schema, max_hops=1)
    for neighbor in fk_neighbors:
        if len(matched_tables) >= 8:
            break
        if neighbor not in matched_tables:
            matched_tables.append(neighbor)

    # ── Step 5: Fetch column detail from PostgreSQL ───────────────────────────
    col_map = await _fetch_column_mappings(connection_id, matched_tables, platform_pool)
    table_rows = await _fetch_table_rows(connection_id, matched_tables, platform_pool)
    table_meta = {r["physical_table"]: r for r in table_rows}

    # ── Step 6: Build RelevantTable list ─────────────────────────────────────
    used_mapping_ids: List[str] = []
    relevant_tables: List[RelevantTable] = []

    for tbl_name in matched_tables:
        meta = table_meta.get(tbl_name, {})
        cols_raw = col_map.get(tbl_name, [])
        columns: List[RelevantColumn] = []
        for c in cols_raw:
            if c.get("is_pii"):
                continue  # Never include PII columns in LLM context
            columns.append(RelevantColumn(
                physical=c["physical_column"],
                logical=c["logical_name"],
                business_label=c["business_label"],
                description=c.get("description") or "",
                is_pii=False,
                is_metric=bool(c.get("is_metric")),
                unit=c.get("unit"),
            ))

        relevant_tables.append(RelevantTable(
            physical=tbl_name,
            logical=meta.get("logical_entity") or tbl_name.replace("_", " ").title(),
            description=meta.get("description") or "",
            columns=columns,
        ))

    # ── Step 7: Few-shot examples ─────────────────────────────────────────────
    few_shots: List[FewShotExample] = []
    try:
        raw_examples = qdrant_store.search_examples(
            org_id=org_id,
            connection_id=connection_id,
            query=query,
            top_n=3,
        )
        for ex in raw_examples:
            if ex.get("question") and ex.get("sql"):
                few_shots.append(FewShotExample(
                    question=ex["question"],
                    sql=ex["sql"],
                    explanation=ex.get("explanation", ""),
                ))
    except Exception as exc:
        logger.debug("Few-shot example fetch failed: %s", exc)

    sage_confidence = sum(seen_tables.values()) / len(seen_tables) if seen_tables else 0.0

    return SageContext(
        relevant_tables=relevant_tables,
        glossary_entries=glossary_entries,
        few_shot_examples=few_shots,
        sage_confidence=round(sage_confidence, 3),
        fallback_mode=False,
        used_mapping_ids=used_mapping_ids,
    )


def build_sage_system_prompt(context: SageContext, raw_ddl: str, intent: str) -> str:
    """
    Build an enriched NL-to-SQL system prompt using Schema Sage context.

    The semantic labels are presented alongside physical names so the LLM
    can reason from business meaning while still generating valid physical SQL.
    """
    lines = [
        "You are a SQL expert generating read-only queries for an analytics database.",
        "",
        "SEMANTIC SCHEMA (physical names → business meaning):",
    ]

    for tbl in context.relevant_tables:
        lines.append(
            f"\n-- {tbl.physical} → '{tbl.logical}'"
            + (f"\n--   {tbl.description}" if tbl.description else "")
        )
        for col in tbl.columns:
            unit_hint = f" [{col.unit}]" if col.unit else ""
            metric_hint = " [METRIC]" if col.is_metric else ""
            lines.append(
                f"   {col.physical} → '{col.business_label}'{unit_hint}{metric_hint}"
            )

    if context.glossary_entries:
        lines.append("\nBUSINESS GLOSSARY:")
        for ge in context.glossary_entries:
            lines.append(f"  '{ge.term}': {ge.definition}")

    lines.append(
        "\nRULES:\n"
        "1. Return ONLY valid JSON: {\"sql\": \"...\", \"explanation\": \"...\", \"confidence\": 0.0-1.0}\n"
        "2. SQL must be a single SELECT statement — no DDL or DML.\n"
        "3. Use physical column/table names in SQL — the semantic labels are for understanding only.\n"
        "4. Always use table aliases when joining.\n"
        "5. Do NOT add a LIMIT clause — enforced automatically.\n"
        "6. Confidence: 1.0 = certain, 0.5 = reasonable guess, 0.3 = low confidence."
    )

    if context.few_shot_examples:
        lines.append("\nFEW-SHOT EXAMPLES (from this organization's actual schema):")
        for ex in context.few_shot_examples:
            lines.append(f'User: {ex.question}')
            lines.append(f'Assistant: {{"sql": "{ex.sql}", "explanation": "{ex.explanation}", "confidence": 0.9}}')
            lines.append("")

    return "\n".join(lines)
