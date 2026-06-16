"""
OrgSQLGenerationPipeline – LLM-powered NL-to-SQL for org-owned databases.

Pipeline steps
──────────────
1. Conversational short-circuit (greetings / farewells).
2. Fast intent classification: classify query into a category so schema
   filtering selects the most relevant tables (vs. the generic top-N approach).
3. Fetch the org's schema (TTL cache → live discovery → background crawl trigger).
4. Schema meta-query short-circuit ("list tables", "what is this db about?").
5. Build a schema-aware system prompt with compact DDL.
6. Call GroqClient to generate JSON: {sql, explanation, confidence}.
7. Run the generated SQL through universal_sql_sanitizer.
8. Execute via DynamicConnectionManager (read-only pool).
9. On SQL execution error: retry up to MAX_RETRIES with error feedback to LLM.
10. Optional: second Groq call to produce a 150-250 word narrative.
11. Audit-log every execution attempt.
12. Legacy fallback: if connection_id is None, return None so the caller can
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
    (re.compile(r"(?<!\d)(\+234|0)[789]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"\b\d{11}\b"), "[REDACTED_NIN]"),
]

# Column name substrings that are inherently sensitive.
# Applied in two places:
#   1. DDL builder — the LLM never sees these columns → can't query them.
#   2. Result scrubber — defense-in-depth before rows reach the client.
_BLOCKED_COLUMNS = frozenset({
    "password", "passw", "hash", "secret", "token", "api_key",
    "salt", "private_key", "otp", "pin", "crypt", "credential",
})

# Maximum columns emitted per table in the LLM system prompt.
_DDL_COL_CAP = 25

# ── Conversational / meta-schema detection ────────────────────────────────────

_CONVERSATIONAL_RE = re.compile(
    r"^\s*("
    r"hi|hello|hey(\s+(there|you|all|everyone|folks|friend|team))?|howdy|greetings|"
    r"good\s+(morning|afternoon|evening|day|night)|"
    r"bye|goodbye|see\s+you(\s+later)?|farewell|take\s+care|ciao|"
    r"thanks?(\s+(you|a\s+lot|so\s+much))?|thank\s+you|cheers|much\s+appreciated|"
    r"ok(ay)?|got\s+it|sure|great|cool|nice|awesome|perfect|wonderful|"
    r"help|what\s+can\s+you\s+do"
    r")[\s!?.]*$",
    re.IGNORECASE,
)

_SCHEMA_META_RE = re.compile(
    r"\b("
    r"what\s+(is\s+this\s+(db|database)|tables?\s+(do\s+you\s+have|are\s+(there|available))|"
    r"data\s+(is\s+)?available|can\s+(i|you)\s+(ask|query|do))|"
    r"tell\s+me\s+about\s+(the\s+)?(db|database|schema)|"
    r"describe\s+(the\s+)?(db|database|schema|tables?)|"
    r"show\s+(me\s+)?(the\s+)?tables?|"
    r"list\s+(all\s+)?(the\s+)?tables?|"
    r"what('?s|\s+is)\s+(in\s+(this|the)\s+)?(db|database)|"
    r"database\s+overview|overview\s+of\s+(the\s+)?(db|database)|"
    r"what\s+kind\s+of\s+data|"
    r"what\s+is\s+this\s+about"
    r")\b",
    re.IGNORECASE,
)


def _is_conversational(query: str) -> bool:
    return bool(_CONVERSATIONAL_RE.match(query))


def _is_schema_meta_query(query: str) -> bool:
    return bool(_SCHEMA_META_RE.search(query))


def _conversational_response(query: str) -> str:
    q = query.strip().lower().rstrip("!?.,")
    if any(w in q for w in ("bye", "goodbye", "see you", "farewell", "take care", "ciao")):
        return "Goodbye! Feel free to return whenever you need data insights."
    if any(w in q for w in ("thank", "thanks", "cheers", "appreciated")):
        return "You're welcome! Let me know if you have more questions."
    return (
        "Hello! I can help you query and analyse your database in plain English. "
        "Some things you can try:\n"
        "• \"How many reports were submitted this month?\"\n"
        "• \"What are the top 5 wards by maternal deliveries?\"\n"
        "• \"What is this database about?\" — for a schema overview."
    )


def _summarize_schema_for_human(schema: Dict[str, Any]) -> str:
    tables = schema.get("tables", [])
    if not tables:
        return "The database schema has not been indexed yet. Try again in a moment."

    tables_sorted = sorted(tables, key=lambda t: t.get("estimated_rows", 0), reverse=True)
    db_name = schema.get("database", "this database")
    db_type = schema.get("db_type", "")
    type_hint = f" ({db_type.upper()})" if db_type else ""

    lines = [f"**{db_name}**{type_hint} contains {len(tables)} table(s):\n"]
    for t in tables_sorted[:12]:
        name = t.get("name", "unknown")
        row_hint = f"~{t['estimated_rows']:,} rows" if t.get("estimated_rows") else "row count unknown"
        safe_cols = [
            c["name"] for c in t.get("columns", [])
            if not _is_blocked_column(c.get("name", ""))
        ][:6]
        col_hint = ", ".join(safe_cols) if safe_cols else "—"
        lines.append(f"• **{name}** ({row_hint}) — {col_hint}")

    if len(tables) > 12:
        lines.append(f"• … and {len(tables) - 12} more table(s)")

    lines.append(
        "\nYou can ask questions in plain English, for example:\n"
        "• \"How many records are in [table]?\"\n"
        "• \"Show me the latest entries in [table]\""
    )
    return "\n".join(lines)


def _redact_pii(text: str) -> str:
    """Replace PII matches with placeholder tokens."""
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _is_blocked_column(name: str) -> bool:
    """Return True if a column name contains any blocked substring."""
    lower = name.lower()
    return any(b in lower for b in _BLOCKED_COLUMNS)


def _scrub_sensitive_columns(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Remove blocked columns from every row.
    Applied after SQL execution (defense-in-depth) and before API serialization.
    Never raises — returns rows unchanged on any error.
    """
    if not rows:
        return rows
    try:
        blocked_keys = {k for k in rows[0] if _is_blocked_column(k)}
        if not blocked_keys:
            return rows
        return [{k: v for k, v in row.items() if k not in blocked_keys} for row in rows]
    except Exception:
        return rows


def _compute_data_facts(data: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Compute literal statistics from query results.

    Replaces raw row dumps in the narrator's context window.  The LLM can only
    narrate what is in these computed facts — it cannot hallucinate values it
    was never given.

    Returns a dict with:
      row_count   int
      columns     dict[col_name → {type, count, min, max, mean, ...}]
    """
    if not data:
        return {"row_count": 0, "columns": {}}

    from collections import Counter

    cols = list(data[0].keys())
    facts: Dict[str, Any] = {"row_count": len(data), "columns": {}}

    for col in cols:
        values = [row.get(col) for row in data if row.get(col) is not None]
        if not values:
            facts["columns"][col] = {"type": "empty", "non_null_count": 0}
            continue

        # Try to coerce to float
        nums: List[float] = []
        for v in values:
            try:
                nums.append(float(v))
            except (TypeError, ValueError):
                break

        if len(nums) == len(values):
            total = sum(nums)
            facts["columns"][col] = {
                "type": "numeric",
                "count": len(nums),
                "min": min(nums),
                "max": max(nums),
                "sum": round(total, 4),
                "mean": round(total / len(nums), 4),
            }
        else:
            str_vals = [str(v) for v in values]
            top5 = Counter(str_vals).most_common(5)
            facts["columns"][col] = {
                "type": "categorical",
                "count": len(str_vals),
                "unique_count": len(set(str_vals)),
                "top_values": [{"value": v, "count": c} for v, c in top5],
            }

    return facts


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


_AUDIT_TIME_COLS = frozenset({
    "created_at", "updated_at", "deleted_at",
    "created_by", "updated_by", "modified_at", "modified_by",
})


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

        # 1. Drop blocked (sensitive) columns — LLM never sees them, can't query them
        safe_cols = [
            col for col in tbl.get("columns", [])
            if not _is_blocked_column(col.get("name", ""))
        ]

        # 2. Sort: PKs first → regular columns → audit-time columns last
        def _col_sort_key(col: Dict[str, Any]) -> Tuple[int, str]:
            name = col.get("name", "").lower()
            if col.get("key") in ("PRI", "p"):
                return (0, name)
            if name in _AUDIT_TIME_COLS:
                return (2, name)
            return (1, name)

        safe_cols.sort(key=_col_sort_key)

        # 3. Hard cap: at most _DDL_COL_CAP columns per table
        safe_cols = safe_cols[:_DDL_COL_CAP]

        for col in safe_cols:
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
8. For columns that likely contain enum or categorical values (e.g. role, status, type, category), infer the exact values from the schema DDL provided. Use those exact strings in WHERE clauses — do not paraphrase or guess casing.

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
        source: Optional[str] = None,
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
        self.source = source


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
        org_name: str = "",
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

        # ── Step 1b: Conversational short-circuit ─────────────────────────────
        # Greetings, farewells, and thanks never need SQL — respond immediately.
        if _is_conversational(query):
            return OrgSQLPipelineResult(
                success=True,
                answer=_conversational_response(query),
                data=None,
                sql_query=None,
                explanation="conversational",
                confidence=1.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error=None,
            )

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

        # ── Step 3b: Schema meta-query short-circuit ──────────────────────────
        # "What is this db about?", "list tables", "describe the schema", etc.
        # Answer directly from schema — no SQL needed.
        if _is_schema_meta_query(query):
            if schema:
                summary = _summarize_schema_for_human(schema)
            else:
                # Schema not yet cached — trigger a background crawl and ask the
                # user to try again in a moment, just like the state pipeline
                # handles a cold-start schema fetch.
                import asyncio as _asyncio
                try:
                    from app.services.connection_sync import crawl_and_cache_schema
                    from app.core.config import settings as _settings
                    _asyncio.create_task(crawl_and_cache_schema(
                        connection_id=connection_id,
                        org_id=org_id,
                        db_type=db_type,
                        platform_pool=self._platform_pool,
                        platform_8400_url=_settings.PLATFORM_8400_INTERNAL_URL,
                        internal_secret=_settings.INTERNAL_BRIDGE_SECRET or "",
                        sage_url="",
                    ))
                except Exception as _crawl_exc:
                    logger.info("Background crawl trigger failed: %s", _crawl_exc)
                summary = (
                    "Your database is being indexed — this usually takes a few seconds. "
                    "Please try again in a moment."
                )
            return OrgSQLPipelineResult(
                success=True,
                answer=summary,
                data=None,
                sql_query=None,
                explanation="schema_overview",
                confidence=1.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error=None,
            )

        # ── Step 4: Build system prompt ────────────────────────────────────────
        if schema:
            from app.core.config import settings as _settings
            max_tables = getattr(_settings, "INTENT_SCHEMA_MAX_TABLES", 12)
            ddl = _compact_ddl_filtered(schema, intent, max_tables)
        else:
            # Schema not yet available — trigger a background crawl (same as the
            # meta-query path) and refuse SQL generation.  Without real DDL the LLM
            # hallucinates table names from unrelated databases it has seen before.
            import asyncio as _asyncio
            try:
                from app.services.connection_sync import crawl_and_cache_schema
                from app.core.config import settings as _settings
                _asyncio.create_task(crawl_and_cache_schema(
                    connection_id=connection_id,
                    org_id=org_id,
                    db_type=db_type,
                    platform_pool=self._platform_pool,
                    platform_8400_url=_settings.PLATFORM_8400_INTERNAL_URL,
                    internal_secret=_settings.INTERNAL_BRIDGE_SECRET or "",
                    sage_url="",
                ))
                logger.info(
                    "Schema unavailable for conn %s — background crawl dispatched, "
                    "returning indexing message to caller",
                    connection_id,
                )
            except Exception as _crawl_exc:
                logger.info("Background crawl trigger failed: %s", _crawl_exc)

            return OrgSQLPipelineResult(
                success=False,
                answer=(
                    "Your database schema is still being indexed — this usually takes "
                    "a few seconds on first use. Please try your question again in a moment."
                ),
                data=None,
                sql_query=None,
                explanation="schema_not_ready",
                confidence=0.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error="Schema not available",
                intent=intent,
            )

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

        t_exec_ms = int((time.monotonic() - t_start) * 1000)

        # ── Step 9: Optional narrative ─────────────────────────────────────────
        answer: Optional[str] = None
        if data is not None and narrate:
            answer = await self._narrate(query, data, org_name)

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
            source="groq_v2",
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
            return _scrub_sensitive_columns(rows), None
        except Exception as exc:
            return None, str(exc)

    async def _narrate(
        self,
        question: str,
        data: List[Dict[str, Any]],
        org_name: str = "",
    ) -> str:
        """
        Produce an executive narrative from org query results.

        Uses the same Insight → Evidence → Implication format as the state query
        pipeline (StateIntelligence._generate_groq) so both pipelines return
        identical response quality.

        Design:
        - Raw rows (up to 20) are passed to the LLM, same as the state pipeline.
        - System prompt instructs executive-grade, structured output with citations.
        - PII is redacted before the result is returned.
        - Fallback to a basic literal summary when the LLM call fails.
        """
        if not data:
            return "No results were found for your query."

        context_name = org_name.strip() or "this organisation"
        row_count = len(data)

        # Format rows the same way StateIntelligence does
        display = data[:20]
        row_lines = "\n".join(
            f"  {i + 1}. " + " | ".join(f"{k}: {v}" for k, v in row.items())
            for i, row in enumerate(display)
        )
        if row_count > 20:
            row_lines += f"\n  ... and {row_count - 20} more rows"

        system_prompt = (
            f"You are an Executive Healthcare Intelligence Assistant for {context_name}.\n\n"
            "Generate a concise, executive-grade insight from the query results provided.\n\n"
            "Rules:\n"
            "1. Use ONLY the data provided — never invent numbers or facts.\n"
            "2. Format: **Insight** -> **Evidence** -> **Implication**\n"
            "3. Keep response under 200 words.\n"
            "4. STRICT: Be purely descriptive. State only what the data shows — nothing more.\n"
            "   - Do NOT write recommendations, advice, or action items.\n"
            "   - Do NOT use phrases like 'should', 'must', 'recommend', 'verify', 'ensure',\n"
            "     'prioritize', 'consider', 'we suggest', 'it is advised'.\n"
            "   - The Implication section must describe what the data pattern means factually,\n"
            "     not what someone should do about it.\n"
            "5. Do NOT address or name any person or organisation in imperative/directive sentences.\n"
            "6. If data is empty, state clearly that no data matches the criteria."
        )

        prompt = (
            f"Question: {question}\n\n"
            f"Query Results ({row_count} row(s)):\n{row_lines}\n\n"
            "Generate an executive insight from the data above."
        )

        try:
            narrative = await groq_client.generate(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=0.3,
                max_tokens=500,
            )
            return _redact_pii(narrative)
        except Exception as exc:
            logger.warning("Narrative generation failed: %s", exc)
            # Fallback: basic literal summary without LLM
            if row_count == 1 and len(data[0]) == 1:
                col, val = next(iter(data[0].items()))
                label = col.replace("_", " ").strip()
                return f"**Insight**: {label.title()} for {context_name} is {val}."
            return f"Query returned {row_count} result(s) for {context_name}."
