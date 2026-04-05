"""
OrgSQLGenerationPipeline – LLM-powered NL-to-SQL for org-owned databases.

Pipeline steps
──────────────
1. Fast intent classification: classify query into a category so schema
   filtering selects the most relevant tables (vs. the generic top-N approach).
2. Fetch the org's schema (from TTL cache or live discovery).
3. Filter tables by intent category + top-row-count; cap at INTENT_SCHEMA_MAX_TABLES.
4. Build a schema-aware system prompt with compact DDL.
5. Call GroqClient to generate JSON: {sql, explanation, confidence}.
6. Run the generated SQL through universal_sql_sanitizer.
7. Execute via DynamicConnectionManager (read-only pool).
8. On SQL execution error: retry up to MAX_RETRIES with error feedback to LLM.
9. Optional: second Groq call to produce a 150-250 word narrative.
10. Audit-log every execution attempt.
11. Legacy fallback: if connection_id is None, return None so the caller can
    route to the existing HIP MySQL pipeline.

Intent classification
─────────────────────
A fast Groq call classifies the query into one of:
  claims | diagnoses | facilities | patients | financial | inventory | other

Then only tables matching category keywords + the highest-traffic tables
(by estimated_rows) are included in the system prompt.  Falls back to the
plain top-15-by-row-count approach if classification fails.

PII redaction
─────────────
Narrative text is scanned with a lightweight regex for emails, E.164 phone
numbers, and 11-digit NIN patterns.  Matches are replaced with [REDACTED].
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from app.services.groq_client import groq_client
from app.services.universal_sql_sanitizer import sanitize
from app.core.connection_manager import DynamicConnectionManager
from app.core.credential_crypto import CredentialCrypto
from app.repositories.org_connection_repo import (
    OrgConnectionRepository,
    QueryAuditRepository,
)

logger = logging.getLogger("hiva.org_sql_pipeline")

MAX_RETRIES = 3
MAX_SCHEMA_TABLES = 15     # fallback (no intent classification)

# Intent category → table-name keyword fragments
_INTENT_KEYWORDS: Dict[str, List[str]] = {
    "claims":      ["claim", "invoice", "submission", "preauth"],
    "diagnoses":   ["diagnos", "icd", "condition", "morbid"],
    "facilities":  ["facilit", "hospital", "clinic", "provider", "hmo"],
    "patients":    ["patient", "enrolle", "beneficiar", "member", "subscriber"],
    "financial":   ["payment", "disburse", "amount", "fee", "premium", "revenue"],
    "inventory":   ["drug", "medicine", "stock", "supply", "pharmacy", "item"],
}

# Fallback: all queries use top-N tables sorted by estimated row count
_INTENT_OTHER = "other"

VALID_INTENTS = set(_INTENT_KEYWORDS) | {_INTENT_OTHER}

# PII patterns for narrative redaction
_PII_PATTERNS = [
    (re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"\b(\+234|0)[789]\d{9}\b"), "[REDACTED_PHONE]"),
    (re.compile(r"\b\d{11}\b"), "[REDACTED_NIN]"),
]


def _redact_pii(text: str) -> str:
    """Replace PII matches with placeholder tokens."""
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# ── Intent classification ──────────────────────────────────────────────────────

async def classify_query_intent(query: str) -> str:
    """
    Fast Groq call to classify the query into one of the intent categories.
    Returns one of VALID_INTENTS.  Falls back to 'other' on any error.
    """
    categories_str = " | ".join(sorted(VALID_INTENTS - {_INTENT_OTHER}))
    prompt = (
        f"Classify this healthcare analytics query into exactly ONE category:\n"
        f"Categories: {categories_str} | other\n\n"
        f"Query: {query}\n\n"
        f"Return ONLY the category name, nothing else."
    )
    try:
        raw = await groq_client.generate(
            prompt=prompt,
            system_prompt=(
                "You are a query classifier. "
                "Reply with ONLY the category name — no punctuation, no explanation."
            ),
            temperature=0.0,
            max_tokens=10,
        )
        intent = raw.strip().lower().split()[0] if raw.strip() else _INTENT_OTHER
        # Strip trailing punctuation
        intent = re.sub(r"[^a-z]", "", intent)
        return intent if intent in VALID_INTENTS else _INTENT_OTHER
    except Exception as exc:
        logger.debug("Intent classification failed (using 'other'): %s", exc)
        return _INTENT_OTHER


def filter_tables_by_intent(
    tables: List[Dict[str, Any]],
    intent: str,
    max_tables: int,
) -> List[Dict[str, Any]]:
    """
    Select up to max_tables tables relevant to *intent*.

    Strategy:
      1. Score each table: +2 if name contains an intent keyword, +0 otherwise.
      2. Sort by (score DESC, estimated_rows DESC).
      3. Return top max_tables.
    """
    keywords = _INTENT_KEYWORDS.get(intent, [])

    def _score(tbl: Dict[str, Any]) -> Tuple[int, int]:
        name = tbl.get("name", "").lower()
        keyword_hit = any(kw in name for kw in keywords)
        rows = tbl.get("estimated_rows") or 0
        return (2 if keyword_hit else 0, rows)

    sorted_tables = sorted(tables, key=_score, reverse=True)
    return sorted_tables[:max_tables]


# ── Schema → system prompt ────────────────────────────────────────────────────

def _compact_ddl(schema: Dict[str, Any], max_tables: int = MAX_SCHEMA_TABLES) -> str:
    """
    Convert a schema dict into compact DDL suitable for a system prompt.

    Output format:
        -- TABLE claims (~12000 rows)
        id INT NOT NULL [PK]
        ...

    Tables are sorted by estimated row count (descending) and capped at max_tables.
    This function handles the *plain top-N* path (no intent filtering).
    """
    tables = schema.get("tables", [])
    tables_sorted = sorted(
        tables, key=lambda t: t.get("estimated_rows", 0), reverse=True
    )[:max_tables]
    return _ddl_from_table_list(tables_sorted, schema)


def _compact_ddl_filtered(
    schema: Dict[str, Any],
    intent: str,
    max_tables: int,
) -> str:
    """DDL with intent-filtered tables."""
    tables = schema.get("tables", [])
    filtered = filter_tables_by_intent(tables, intent, max_tables)
    return _ddl_from_table_list(filtered, schema)


def _ddl_from_table_list(
    tables: List[Dict[str, Any]], schema: Dict[str, Any]
) -> str:
    lines: List[str] = [
        f"-- Database: {schema.get('database', 'unknown')} ({schema.get('db_type', 'mysql')})"
    ]
    for tbl in tables:
        rows_hint = (
            f"~{tbl['estimated_rows']:,} rows" if tbl.get("estimated_rows") else "rows unknown"
        )
        lines.append(f"\n-- TABLE {tbl['name']} ({rows_hint})")
        for col in tbl.get("columns", []):
            pk_marker = " [PK]" if col.get("key") in ("PRI", "p") else ""
            nullable = "" if col.get("nullable", True) else " NOT NULL"
            lines.append(f"  {col['name']} {col['type']}{nullable}{pk_marker}")
    return "\n".join(lines)


def _build_system_prompt(ddl: str) -> str:
    return f"""You are a SQL expert generating read-only queries for a healthcare analytics database.

DATABASE SCHEMA:
{ddl}

RULES:
1. Return ONLY valid JSON: {{"sql": "...", "explanation": "...", "confidence": 0.0-1.0}}
2. SQL must be a single SELECT statement (no DDL, DML, or multiple statements).
3. Always use table aliases when joining.
4. Prefer COUNT(*), SUM(), AVG() for aggregations.
5. Do NOT add a LIMIT clause — it will be enforced automatically.
6. For date ranges, use standard SQL date functions appropriate for the database type.
7. Confidence: 1.0 = certain schema match, 0.5 = reasonable guess, 0.3 = low confidence.

FEW-SHOT EXAMPLES:
User: How many active facilities are there?
Assistant: {{"sql": "SELECT COUNT(*) AS active_facilities FROM facilities WHERE status = 'active'", "explanation": "Counts facilities with active status", "confidence": 0.9}}

User: What are the top 5 states by claim volume this year?
Assistant: {{"sql": "SELECT state_code, COUNT(*) AS claim_count FROM claims WHERE YEAR(created_at) = YEAR(CURDATE()) GROUP BY state_code ORDER BY claim_count DESC", "explanation": "Aggregates claims by state filtered to current year", "confidence": 0.85}}

User: Average claim amount per LGA last month?
Assistant: {{"sql": "SELECT lga, AVG(amount) AS avg_amount FROM claims WHERE MONTH(created_at) = MONTH(DATE_SUB(CURDATE(), INTERVAL 1 MONTH)) AND YEAR(created_at) = YEAR(DATE_SUB(CURDATE(), INTERVAL 1 MONTH)) GROUP BY lga ORDER BY avg_amount DESC", "explanation": "Average claim amount grouped by LGA for last month", "confidence": 0.8}}
"""


def _parse_llm_response(raw: str) -> Tuple[Optional[str], Optional[str], float]:
    """
    Extract (sql, explanation, confidence) from raw LLM output.
    Tries full JSON first; falls back to extracting the sql field with regex.
    Returns (None, None, 0.0) on complete parse failure.
    """
    # Strip markdown code fences if present
    clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()

    # Try JSON parse
    try:
        data = json.loads(clean)
        return data.get("sql"), data.get("explanation", ""), float(data.get("confidence", 0.5))
    except (json.JSONDecodeError, ValueError):
        pass

    # Regex fallback: extract the sql value from the JSON fragment
    m = re.search(r'"sql"\s*:\s*"((?:[^"\\]|\\.)*)"', clean, re.DOTALL)
    if m:
        sql = m.group(1).replace('\\"', '"').replace("\\n", "\n")
        return sql, "Parsed via regex fallback", 0.4

    return None, None, 0.0


# ── Result type ────────────────────────────────────────────────────────────────

class OrgSQLPipelineResult:
    """Value object returned by OrgSQLGenerationPipeline.run()."""

    def __init__(
        self,
        *,
        success: bool,
        answer: Optional[str],
        data: Optional[List[Dict[str, Any]]],
        sql_query: Optional[str],
        explanation: Optional[str],
        confidence: float,
        execution_ms: int,
        row_count: int,
        query_id: Optional[str],
        error: Optional[str],
        legacy_fallback: bool = False,
        intent: Optional[str] = None,
    ):
        self.success = success
        self.answer = answer
        self.data = data
        self.sql_query = sql_query
        self.explanation = explanation
        self.confidence = confidence
        self.execution_ms = execution_ms
        self.row_count = row_count
        self.query_id = query_id
        self.error = error
        self.legacy_fallback = legacy_fallback
        self.intent = intent


# ── Main pipeline ──────────────────────────────────────────────────────────────

class OrgSQLGenerationPipeline:
    """
    End-to-end NL-to-SQL pipeline for org-owned databases.

    Parameters
    ──────────
    platform_pool       asyncpg.Pool for the platform metadata DB.
    connection_manager  DynamicConnectionManager singleton.
    crypto              CredentialCrypto singleton.
    """

    def __init__(
        self,
        platform_pool,               # asyncpg.Pool or None
        connection_manager: Optional[DynamicConnectionManager],
        crypto: Optional[CredentialCrypto],
    ):
        self._platform_pool = platform_pool
        self._mgr = connection_manager
        self._crypto = crypto

    async def run(
        self,
        query: str,
        org_id: str,
        connection_id: Optional[str],
        session_id: Optional[str],
        user_id: str,
        max_rows: int = 1000,
        narrate: bool = True,
    ) -> OrgSQLPipelineResult:
        """
        Execute the full pipeline and return an OrgSQLPipelineResult.

        Returns legacy_fallback=True if connection_id is None — the caller
        should then route to the existing HIP MySQL pipeline.
        """
        t_start = time.monotonic()

        # ── Legacy fallback: no connection_id ─────────────────────────────────
        if not connection_id:
            return OrgSQLPipelineResult(
                success=False,
                answer=None,
                data=None,
                sql_query=None,
                explanation=None,
                confidence=0.0,
                execution_ms=0,
                row_count=0,
                query_id=None,
                error="No connection_id provided",
                legacy_fallback=True,
            )

        # ── Guard: infrastructure must be available ────────────────────────────
        if not self._platform_pool or not self._mgr or not self._crypto:
            return OrgSQLPipelineResult(
                success=False,
                answer=None,
                data=None,
                sql_query=None,
                explanation=None,
                confidence=0.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error="Platform infrastructure not available",
            )

        # ── Step 1: Fetch connection row ───────────────────────────────────────
        repo = OrgConnectionRepository(self._platform_pool)
        audit = QueryAuditRepository(self._platform_pool)

        conn_row = await repo.get_by_id(connection_id, org_id)
        if not conn_row:
            return OrgSQLPipelineResult(
                success=False,
                answer=None,
                data=None,
                sql_query=None,
                explanation=None,
                confidence=0.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error=f"Connection {connection_id!r} not found or access denied",
            )

        db_type = conn_row.get("db_type", "mysql")

        # ── Step 2: Intent classification ─────────────────────────────────────
        intent = await classify_query_intent(query)
        logger.debug("Intent classified as %r for query: %s", intent, query[:60])

        # ── Step 3: Get schema (cache-first) ──────────────────────────────────
        schema: Optional[Dict[str, Any]] = None
        try:
            from app.services.schema_discovery import get_cached_schema, refresh_schema_cache
            from app.core.config import settings as _settings

            schema = await get_cached_schema(connection_id, self._platform_pool)
            if not schema:
                schema = await refresh_schema_cache(
                    conn_row,
                    org_id,
                    self._mgr,
                    self._platform_pool,
                    ttl_seconds=_settings.SCHEMA_CACHE_TTL_SECONDS,
                )
        except Exception as exc:
            logger.warning("Schema fetch failed for conn %s: %s", connection_id, exc)

        # ── Step 3b: Schema Sage context retrieval ────────────────────────────
        import asyncio as _asyncio
        sage_context: Optional[Dict[str, Any]] = None
        sage_available = False
        try:
            from app.services.schema_sage import get_sage_context, build_sage_prompt
            sage_context = await _asyncio.wait_for(
                get_sage_context(
                    connection_id=connection_id,
                    org_id=org_id,
                    query=query,
                    platform_pool=self._platform_pool,
                    raw_schema=schema,
                ),
                timeout=2.0,
            )
            sage_available = not sage_context.get("fallback_mode", True)
        except Exception as _sage_exc:
            logger.info(
                "Schema Sage context unavailable (%s) — using raw schema",
                type(_sage_exc).__name__,
            )

        # ── Step 4: Build system prompt ────────────────────────────────────────
        if schema:
            from app.core.config import settings as _settings
            max_tables = getattr(_settings, "INTENT_SCHEMA_MAX_TABLES", 12)
            ddl = _compact_ddl_filtered(schema, intent, max_tables)
        else:
            ddl = "(Schema not available)"

        if sage_available and sage_context:
            try:
                sage_prompt = build_sage_prompt(sage_context, ddl, intent)
                system_prompt = sage_prompt if sage_prompt else _build_system_prompt(ddl)
            except Exception:
                system_prompt = _build_system_prompt(ddl)
                sage_available = False
        else:
            system_prompt = _build_system_prompt(ddl)

        # ── Steps 5-8: LLM → sanitize → execute (with retry) ─────────────────
        sql_query: Optional[str] = None
        explanation: Optional[str] = None
        confidence: float = 0.0
        data: Optional[List[Dict[str, Any]]] = None
        error: Optional[str] = None
        was_blocked = False
        block_reason: Optional[str] = None
        last_error_feedback = ""

        for attempt in range(MAX_RETRIES):
            prompt = query
            if last_error_feedback:
                prompt = (
                    f"Original question: {query}\n\n"
                    f"Previous SQL attempt failed with: {last_error_feedback}\n\n"
                    "Please generate a corrected SQL query."
                )

            try:
                raw_response = await groq_client.generate(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=0.1,
                    max_tokens=1000,
                )
            except Exception as exc:
                error = f"LLM call failed: {exc}"
                logger.error("OrgSQL LLM error (attempt %d): %s", attempt + 1, exc)
                break

            sql_query, explanation, confidence = _parse_llm_response(raw_response)

            if not sql_query:
                error = "LLM did not return a parseable SQL query"
                last_error_feedback = "The response was not valid JSON with a 'sql' field."
                continue

            # Sanitize
            clean_sql, san_err = sanitize(sql_query, dialect=db_type, max_rows=max_rows)
            if san_err:
                error = f"SQL rejected by safety gate: {san_err}"
                was_blocked = True
                block_reason = san_err
                last_error_feedback = san_err
                sql_query = None
                continue

            sql_query = clean_sql
            was_blocked = False
            block_reason = None

            # Execute
            try:
                data, error = await self._execute_sql(sql_query, conn_row, org_id)
                if error:
                    last_error_feedback = error
                    continue
                # Success
                error = None
                break
            except Exception as exc:
                last_error_feedback = str(exc)
                error = str(exc)
                logger.warning(
                    "SQL execution error (attempt %d/%d): %s", attempt + 1, MAX_RETRIES, exc
                )

        # ── Step 8b: Schema Sage rewrite (if all retries failed + Sage active) ──
        if error and sage_available and sage_context:
            try:
                from app.services.schema_sage import rewrite_sql as _sage_rewrite
                rw = await _asyncio.wait_for(
                    _sage_rewrite(
                        failed_sql=sql_query or "",
                        error_message=error,
                        original_query=query,
                        connection_id=connection_id,
                        org_id=org_id,
                        mapping_ids_used=sage_context.get("used_mapping_ids", []),
                        platform_pool=self._platform_pool,
                    ),
                    timeout=5.0,
                )
                if rw.get("success") and rw.get("rewritten_sql"):
                    rw_data, rw_err = await self._execute_sql(rw["rewritten_sql"], conn_row, org_id)
                    if not rw_err:
                        data, error, sql_query = rw_data, None, rw["rewritten_sql"]
                        explanation = rw.get("explanation", explanation)
                        logger.info("Schema Sage rewrite succeeded for conn=%s", connection_id)
            except Exception as _rw_exc:
                logger.info("Schema Sage rewrite unavailable: %s", type(_rw_exc).__name__)

        t_exec_ms = int((time.monotonic() - t_start) * 1000)

        # ── Step 9: Optional narrative ─────────────────────────────────────────
        answer: Optional[str] = None
        if data is not None and narrate:
            answer = await self._narrate(query, data, explanation or "")

        # ── Step 10: Record prometheus metric ──────────────────────────────────
        try:
            from app.core.prometheus_metrics import agency_metrics
            agency_metrics.record_chat_query(
                org_id=org_id,
                connection_id=connection_id,
                success=data is not None,
                latency_seconds=t_exec_ms / 1000,
            )
        except Exception:
            pass

        # ── Step 11: Audit log ────────────────────────────────────────────────
        query_id: Optional[str] = None
        try:
            query_id = await audit.log(
                org_id=org_id,
                conn_id=connection_id,
                user_id=user_id,
                nl_query=query,
                generated_sql=sql_query,
                row_count_returned=len(data) if data else 0,
                execution_ms=t_exec_ms,
                was_blocked=was_blocked,
                block_reason=block_reason,
                client_ip=None,
            )
        except Exception as exc:
            logger.warning("Audit log failed: %s", exc)

        # ── Step 11b: Schema Sage feedback (non-blocking) ────────────────────
        if sage_available and sage_context:
            try:
                from app.services.schema_sage import record_feedback as _sage_feedback
                from app.services.schema_sage.refiner import classify_failure_type
                _asyncio.create_task(_sage_feedback(
                    connection_id=connection_id,
                    org_id=org_id,
                    was_successful=data is not None,
                    query_id=query_id,
                    mapping_ids=sage_context.get("used_mapping_ids", []),
                    failure_type=classify_failure_type(error) if error else None,
                    failure_detail=error,
                    platform_pool=self._platform_pool,
                ))
            except Exception:
                pass

        return OrgSQLPipelineResult(
            success=data is not None,
            answer=answer,
            data=data,
            sql_query=sql_query,
            explanation=explanation,
            confidence=confidence,
            execution_ms=t_exec_ms,
            row_count=len(data) if data else 0,
            query_id=query_id,
            error=error,
            intent=intent,
        )

    async def _execute_sql(
        self,
        sql: str,
        conn_row: Dict[str, Any],
        org_id: str,
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        """
        Execute *sql* through the DynamicConnectionManager.
        Returns (rows, None) on success or (None, error_message) on failure.
        """
        conn_id = str(conn_row["id"])
        db_type = conn_row.get("db_type", "mysql")
        rows: List[Dict[str, Any]] = []

        try:
            async with self._mgr.get_connection(conn_id, conn_row, org_id) as (conn, _):
                if db_type == "mysql":
                    async with conn.cursor() as cur:
                        await cur.execute(sql)
                        cols = [d[0] for d in cur.description] if cur.description else []
                        raw_rows = await cur.fetchall()
                        for row in raw_rows:
                            rows.append(dict(zip(cols, row)))
                else:
                    # asyncpg returns Record objects
                    records = await conn.fetch(sql)
                    for rec in records:
                        rows.append(dict(rec))
            return rows, None
        except Exception as exc:
            return None, str(exc)

    async def _narrate(
        self,
        question: str,
        data: List[Dict[str, Any]],
        explanation: str,
    ) -> str:
        """
        Call the LLM to produce a 150-250 word narrative summary of the query results.
        Redacts PII from the final text before returning.
        """
        if not data:
            return "No results were found for your query."

        sample = data[:20]
        data_preview = json.dumps(sample, default=str, indent=None)

        prompt = (
            f"Question: {question}\n\n"
            f"SQL explanation: {explanation}\n\n"
            f"Query results (sample of up to 20 rows):\n{data_preview}\n\n"
            "Write a concise 150-250 word narrative summary of these healthcare analytics results. "
            "Focus on key insights, trends, and actionable observations. "
            "Do not repeat raw numbers verbatim — synthesize meaning."
        )

        try:
            narrative = await groq_client.generate(
                prompt=prompt,
                system_prompt=(
                    "You are a healthcare analytics narrator. "
                    "Summarise query results in clear, professional language for health officials."
                ),
                temperature=0.4,
                max_tokens=400,
            )
            return _redact_pii(narrative)
        except Exception as exc:
            logger.warning("Narrative generation failed: %s", exc)
            return f"Query returned {len(data)} row(s). {explanation or ''}".strip()
