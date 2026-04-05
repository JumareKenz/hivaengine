"""
Query Rewrite Engine — rewrites failed SQL using the semantic knowledge graph.

Activated only after the retry loop in org_sql_pipeline.py exhausts
all MAX_RETRIES attempts. Never on the first failure.

Safety invariants (never relaxed):
  - No DDL or DML
  - is_pii columns excluded from all rewrites
  - LIMIT enforcement applied to rewritten SQL
  - Org isolation maintained
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.services.schema_sage.models import RewriteResult

logger = logging.getLogger("hiva.sage.rewrite")


def _diagnose_error(error_message: str) -> str:
    """Classify the SQL error to guide rewrite strategy."""
    err = error_message.lower()
    if "table" in err and ("not exist" in err or "unknown" in err or "doesn't exist" in err):
        return "wrong_table"
    if "column" in err and ("not exist" in err or "unknown" in err):
        return "wrong_column"
    if "join" in err or "ambiguous" in err:
        return "join_issue"
    if "syntax" in err or "near" in err:
        return "syntax"
    return "unknown"


async def rewrite(
    failed_sql: str,
    error_message: str,
    original_query: str,
    mapping_ids_used: List[str],
    connection_id: str,
    org_id: str,
    platform_pool,
) -> RewriteResult:
    """
    Attempt to rewrite a failed SQL query using the semantic map.
    Returns RewriteResult with success=True and rewritten_sql if fixed.
    """
    diagnosis = _diagnose_error(error_message)
    logger.debug("Rewrite diagnosis: %s for error: %.100s", diagnosis, error_message)

    try:
        semantic_map = await _load_semantic_map(connection_id, platform_pool)
    except Exception as exc:
        logger.debug("Semantic map load failed for rewrite: %s", exc)
        return RewriteResult(success=False, attempt_detail="semantic map unavailable")

    if not semantic_map:
        return RewriteResult(success=False, attempt_detail="no semantic mappings found")

    if diagnosis == "ambiguous":
        return RewriteResult(
            success=False,
            clarification_needed=(
                "This query contains an ambiguous reference I couldn't resolve automatically. "
                "Could you clarify which " + _extract_ambiguous_term(error_message) + " you mean?"
            ),
            attempt_detail="ambiguous reference — clarification required",
        )

    # Build a targeted rewrite prompt
    schema_context = _build_rewrite_context(semantic_map, failed_sql, diagnosis)

    rewritten = await _call_groq_rewrite(
        failed_sql=failed_sql,
        error_message=error_message,
        original_query=original_query,
        schema_context=schema_context,
        diagnosis=diagnosis,
    )

    if not rewritten:
        return RewriteResult(
            success=False,
            attempt_detail=f"Groq rewrite produced no valid SQL (diagnosis: {diagnosis})",
        )

    # Validate rewritten SQL through sanitizer
    try:
        from app.services.universal_sql_sanitizer import sanitize
        clean_sql, san_err = sanitize(rewritten, dialect="mysql", max_rows=1000)
        if san_err:
            return RewriteResult(
                success=False,
                rewritten_sql=rewritten,
                attempt_detail=f"Rewritten SQL rejected by safety gate: {san_err}",
            )
        return RewriteResult(
            success=True,
            rewritten_sql=clean_sql,
            explanation=f"Schema Sage corrected the query (diagnosis: {diagnosis})",
            attempt_detail=f"diagnosis={diagnosis}",
        )
    except Exception as exc:
        logger.debug("Rewrite sanitization failed: %s", exc)
        return RewriteResult(success=False, attempt_detail=str(exc))


async def _load_semantic_map(
    connection_id: str,
    platform_pool,
) -> List[Dict[str, Any]]:
    """Load physical_table → columns mapping for this connection."""
    async with platform_pool.acquire() as db:
        rows = await db.fetch(
            """
            SELECT sm.physical_table, sm.logical_entity,
                   cm.physical_column, cm.logical_name, cm.business_label,
                   cm.is_pii, cm.data_type
            FROM sage_semantic_mappings sm
            JOIN sage_column_mappings cm ON cm.mapping_id = sm.id
            WHERE sm.connection_id = $1
              AND sm.is_active = TRUE
              AND cm.is_active = TRUE
              AND cm.is_pii = FALSE
            ORDER BY sm.physical_table, cm.physical_column
            """,
            connection_id,
        )

    # Restructure into {table: {logical, columns: [...]}}
    result: Dict[str, Dict] = {}
    for r in rows:
        tbl = r["physical_table"]
        if tbl not in result:
            result[tbl] = {"logical": r["logical_entity"], "columns": []}
        result[tbl]["columns"].append({
            "physical": r["physical_column"],
            "logical": r["logical_name"],
            "label": r["business_label"],
            "type": r["data_type"],
        })

    return [{"table": k, **v} for k, v in result.items()]


def _build_rewrite_context(
    semantic_map: List[Dict[str, Any]],
    failed_sql: str,
    diagnosis: str,
) -> str:
    """Build a compact schema context focused on tables likely needed for the rewrite."""
    # Extract table names referenced in the failed SQL
    sql_upper = failed_sql.upper()
    relevant = []
    for entry in semantic_map:
        tbl = entry["table"]
        if tbl.upper() in sql_upper or any(
            col["physical"].upper() in sql_upper for col in entry.get("columns", [])
        ):
            relevant.append(entry)

    # If no match, include all tables (cap at 6)
    if not relevant:
        relevant = semantic_map[:6]

    lines: List[str] = ["Available physical schema:"]
    for entry in relevant[:6]:
        col_list = ", ".join(
            f"{c['physical']} ({c['type']})"
            for c in entry.get("columns", [])[:10]
        )
        lines.append(f"  TABLE {entry['table']} ('{entry['logical']}'): {col_list}")

    return "\n".join(lines)


async def _call_groq_rewrite(
    failed_sql: str,
    error_message: str,
    original_query: str,
    schema_context: str,
    diagnosis: str,
) -> Optional[str]:
    """Call Groq to produce a corrected SQL."""
    from app.services.groq_client import groq_client

    prompt = (
        f"The following SQL query failed:\n{failed_sql}\n\n"
        f"Error: {error_message}\n\n"
        f"Original question: {original_query}\n\n"
        f"Diagnosed issue: {diagnosis}\n\n"
        f"{schema_context}\n\n"
        "Rewrite the SQL to fix the error using the correct physical names from the schema above.\n"
        "Rules: single SELECT only, no DDL/DML, use physical names not logical names.\n"
        "Return ONLY the corrected SQL query. No explanation. No markdown."
    )

    try:
        raw = await groq_client.generate(
            prompt=prompt,
            system_prompt=(
                "You are a SQL correction assistant. "
                "Fix the SQL error using the correct physical schema names. "
                "Return only the corrected SQL. No markdown, no explanation."
            ),
            temperature=0.0,
            max_tokens=600,
        )
        # Strip any accidental markdown
        sql = re.sub(r"```(?:sql)?", "", raw).strip().strip("`").strip()
        if sql.upper().startswith("SELECT"):
            return sql
        # Try extracting a SELECT from within the response
        m = re.search(r"(SELECT\s+.+)", sql, re.IGNORECASE | re.DOTALL)
        if m:
            return m.group(1).strip()
        return None
    except Exception as exc:
        logger.debug("Groq rewrite call failed: %s", exc)
        return None


def _extract_ambiguous_term(error_message: str) -> str:
    """Try to extract the ambiguous term from an error message."""
    m = re.search(r"'([^']+)'", error_message)
    if m:
        return f"'{m.group(1)}'"
    return "field or table"
