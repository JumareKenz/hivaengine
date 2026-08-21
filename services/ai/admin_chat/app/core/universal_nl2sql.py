"""
Universal NL-to-SQL Engine for org-owned databases — the engine behind
HivaLink, HIVA's DB/API-connect-and-chat product: an org connects its own
database and queries it in natural language.

Ports the best capabilities from the retired v1 OrgSQLGenerationPipeline
into a clean, self-contained class that serves both the platform API and
the existing v2 state-router fallback (backward-compatible org queries).

Capabilities inherited from v1 (org_sql_pipeline.py)
--------------------------------------------------
• Conversational short-circuit (greetings / farewells)
• Fast intent classification for large-schema filtering
• Schema meta-query short-circuit ("list tables", "what is this db about?")
• Cache-first schema fetch (org_schema_cache → live discovery)
• Compact DDL prompt construction with intent-filtered tables
• JSON-mode LLM response parsing with regex fallback
• Universal SQL sanitizer (Layer-3 read-only enforcement)
• Retry loop with error feedback (up to MAX_RETRIES)
• Optional executive narrative generation with PII redaction
• Prometheus metrics + audit logging

New capabilities
----------------
• Redis cache keys are namespaced by org_id + connection_id
• Generic prompt builder (no hard-coded state joins)
• Dual read-only enforcement (session-level + sanitizer-level)
• Graceful degradation when schema or LLM is unavailable
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings

logger = logging.getLogger("hiva.universal_nl2sql")

# ── Constants ────────────────────────────────────────────────────────────────

MAX_RETRIES = 3
MAX_SCHEMA_TABLES = 15  # fallback when intent classification fails
_DDL_COL_CAP = 25

# Intent category → table-name keyword fragments.
# These are universal/generic categories that work across all database domains.
# The engine supplements these with schema-derived keywords at query time.
_INTENT_KEYWORDS: Dict[str, List[str]] = {
    "users":       ["user", "account", "member", "subscriber", "customer", "client",
                    "staff", "employee", "person", "profile", "contact"],
    "transactions":["transaction", "payment", "order", "invoice", "sale", "purchase",
                    "receipt", "charge", "billing", "claim", "submission"],
    "content":     ["post", "article", "product", "item", "document", "record",
                    "entry", "content", "message", "note", "comment", "event"],
    "analytics":   ["log", "event", "metric", "stat", "analytic", "report",
                    "audit", "activity", "session", "visit", "click", "view"],
    "reference":   ["categor", "type", "status", "code", "config", "setting",
                    "lookup", "master", "enum", "role", "permission"],
    "relations":   ["relation", "mapping", "link", "join", "assoc", "bridge",
                    "connect", "assign", "group", "team", "org"],
}
_INTENT_OTHER = "other"
VALID_INTENTS = set(_INTENT_KEYWORDS) | {_INTENT_OTHER}

# PII patterns for narrative redaction
_PII_PATTERNS = [
    (re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)(\+234|0)[789]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"\b\d{11}\b"), "[REDACTED_NIN]"),
]

# Sensitive column substrings — DDL builder + result scrubber
_BLOCKED_COLUMNS = frozenset({
    "password", "passw", "hash", "secret", "token", "api_key",
    "salt", "private_key", "otp", "pin", "crypt", "credential",
    "ciphertext", "encrypted", "key_id",
})

# Conversational / meta-schema detection (ported from v1)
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

# Follow-up / reflective patterns — require previous-answer context, not SQL
_FOLLOWUP_RE = re.compile(
    r"^\s*("
    r"what\s+does\s+that\s+(mean|imply|suggest|indicate)(\s+exactly)?|"
    r"what\s+do\s+(you|those)\s+mean|"
    r"can\s+you\s+explain(\s+(that|more|further))?|"
    r"explain\s+(that|this|it)(\s+to\s+me)?|"
    r"why\s+(is|do you think)\s+that|"
    r"is\s+that\s+(a\s+lot|normal|unusual|good|bad|expected|high|low|ok|okay|concerning)|"
    r"tell\s+me\s+more(\s+about\s+(that|this|it))?|"
    r"what\s+should\s+i\s+(do|know|think)\s+about\s+(that|this)|"
    r"so\s+what(\s+does\s+that\s+mean)?|"
    r"and\s+why(\s+is\s+that)?|"
    r"how\s+come|"
    r"why\s+is\s+that|"
    r"what\s+do\s+you\s+think(\s+about\s+that)?|"
    r"should\s+i\s+be\s+(worried|concerned|happy)"
    r")[\s!?.]*$",
    re.IGNORECASE,
)

# Open-ended analytical / anomaly-detection prompts
_ANOMALY_RE = re.compile(
    r"^\s*("
    r"(is\s+there\s+)?anything\s+(unusual|weird|strange|off|wrong|anomalous|interesting|notable)(\s+(in|about|with)\s+(this|the|my)\s*(data(base)?|system|platform))?|"
    r"what\s+(stands?\s+out|looks?\s+(off|unusual|weird|strange|wrong|different))|"
    r"what\s+should\s+i\s+(be\s+)?(paying\s+attention\s+to|watching|looking\s+at|worried\s+about|know\s+about)|"
    r"give\s+me\s+a\s+(health\s+check|overview|summary|status|diagnostic|report)(\s+(on|of)\s+(the\s+)?(data|platform|system))?|"
    r"any\s+(issues?|problems?|concerns?|red\s+flags?|anomalies)|"
    r"how\s+(is|are)\s+(things?|the\s+(data|platform|system))\s+(looking|doing|going)|"
    r"(data|platform|system)\s+(health|status|overview)|"
    r"what('?s|\s+is)\s+(going\s+on|happening)(\s+(with|in)\s+(the\s+)?(data|platform|system))?|"
    r"what\s+needs\s+attention(\s+(on|in)\s+(this|the)\s*(platform|system|data(base)?))?|"
    r"what\s+(areas?|things?)\s+(need|require)\s+(attention|follow[- ]?up|action)"
    r")[\s!?.]*$",
    re.IGNORECASE,
)

# Acknowledgements with commentary — conversational but not a greeting
_ACKNOWLEDGE_RE = re.compile(
    r"^\s*("
    r"interesting|fascinating|wow|huh|hmm+|"
    r"that('?s| is)\s+(helpful|useful|good|great|surprising|weird|strange|a lot|concerning)|"
    r"good\s+to\s+know|makes\s+sense|i\s+see"
    r")[\s,!?.—–-]*("
    r"(thanks?|thank\s+you|cheers)"
    r")?[\s!?.]*$",
    re.IGNORECASE,
)

_SCHEMA_META_RE = re.compile(
    r"\b("
    r"what\s+(is\s+this\s+(db|database)|tables?\s+(do\s+you\s+have|are\s+(there|available|in\s+(this|the)\s+(db|database)))|"
    r"data\s+(is\s+)?available|can\s+(i|you)\s+(ask|query|do))|"
    r"tell\s+me\s+about\s+(the\s+)?(db|database|schema)|"
    r"describe\s+(the\s+)?(db|database|schema|tables?)|"
    r"show\s+(me\s+)?(the\s+|all\s+)?tables\b|"
    r"list\s+(all\s+)?(the\s+)?tables?\b|"
    r"what('?s|\s+is)\s+(in\s+(this|the)\s+)?(db|database)|"
    r"database\s+overview|overview\s+of\s+(the\s+)?(db|database)|"
    r"what\s+kind\s+of\s+data|"
    r"what\s+is\s+this\s+about|"
    r"what\s+collections?\s+(are|do)\s+"
    r")\b",
    re.IGNORECASE,
)

_AUDIT_TIME_COLS = frozenset({
    "created_at", "updated_at", "deleted_at",
    "created_by", "updated_by", "modified_at", "modified_by",
})

# Stop-words stripped when extracting query keywords for schema-aware table matching
_QUERY_STOP_WORDS = frozenset({
    "a", "an", "the", "and", "or", "not", "in", "on", "at", "to", "of",
    "for", "is", "are", "was", "were", "be", "been", "being", "have",
    "has", "had", "do", "does", "did", "will", "would", "should", "could",
    "can", "may", "might", "shall", "it", "its", "this", "that", "these",
    "those", "all", "any", "some", "no", "so", "as", "by", "with", "from",
    "into", "through", "how", "many", "much", "what", "which", "who",
    "where", "when", "why", "show", "get", "give", "list", "find", "me",
    "my", "you", "your", "their", "our", "we", "i", "count", "total",
    "number", "per", "each", "every", "between", "last", "first", "top",
    "bottom", "recent", "latest", "data", "records", "rows", "entries",
    "give", "fetch", "retrieve", "return", "select", "query",
})


# ── Result dataclass ───────────────────────────────────────────────────────────

@dataclass
class UniversalQueryResult:
    success: bool
    answer: Optional[str]
    data: Optional[List[Dict[str, Any]]]
    sql_query: Optional[str]
    explanation: Optional[str]
    confidence: float
    execution_ms: int
    row_count: int
    query_id: Optional[str]
    error: Optional[str]
    intent: Optional[str] = None
    source: Optional[str] = None
    was_blocked: bool = False
    block_reason: Optional[str] = None


@dataclass
class SchemaResolutionResult:
    """Structured counterpart to UniversalQueryResult, for callers that want the schema
    snapshot itself (org_schema_cache's JSON shape — see schema_discovery.py's module
    docstring) rather than a natural-language answer about it."""
    success: bool
    connection_id: Optional[str]
    db_type: Optional[str]
    schema: Optional[Dict[str, Any]]
    error: Optional[str] = None


# ── Session context store (for conversational follow-ups) ────────────────────

_session_context_store: Dict[str, str] = {}


async def _get_session_context(session_id: Optional[str]) -> Optional[str]:
    """Retrieve the last answer from this session for follow-up context."""
    if not session_id:
        return None
    # In-memory first (always works within the same process)
    if session_id in _session_context_store:
        return _session_context_store[session_id]
    # Fallback to Redis for cross-restart persistence
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache is None or not cache.is_available:
            return None
        raw = await cache._client.get(f"hiva:session_ctx:{session_id}")
        return raw.decode("utf-8") if raw else None
    except Exception:
        return None


async def _set_session_context(session_id: Optional[str], answer: str) -> None:
    """Store the latest answer for this session (TTL 30 min)."""
    if not session_id or not answer:
        return
    # In-memory store (immediate availability for follow-ups)
    _session_context_store[session_id] = answer[:1000]
    # Cap in-memory store size (evict oldest if > 500 sessions)
    if len(_session_context_store) > 500:
        oldest = next(iter(_session_context_store))
        del _session_context_store[oldest]
    # Also persist to Redis for durability
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache is None or not cache.is_available:
            return
        await cache._client.set(
            f"hiva:session_ctx:{session_id}",
            answer[:1000],
            ex=1800,
        )
    except Exception:
        pass


# ── Pre-routing classifier ───────────────────────────────────────────────────

def _is_anomaly_query(query: str) -> bool:
    return bool(_ANOMALY_RE.match(query))


def _is_conversational(query: str) -> bool:
    return bool(_CONVERSATIONAL_RE.match(query))


def _is_followup(query: str) -> bool:
    return bool(_FOLLOWUP_RE.match(query))


def _is_acknowledgement(query: str) -> bool:
    return bool(_ACKNOWLEDGE_RE.match(query))


def _conversational_response(query: str) -> str:
    q = query.strip().lower().rstrip("!?.,")
    if any(w in q for w in ("bye", "goodbye", "see you", "farewell", "take care", "ciao")):
        return "Goodbye! Feel free to return whenever you need data insights."
    if any(w in q for w in ("thank", "thanks", "cheers", "appreciated")):
        return "You're welcome! Let me know if you have more questions about the data."
    return (
        "Hello! I can help you query and analyse your database in plain English.\n"
        "I automatically understand your database structure — just ask naturally:\n"
        '• "Show me all users"\n'
        '• "How many records were created this month?"\n'
        '• "What are the top 10 entries by value?"\n'
        '• "What is this database about?" — for a full schema overview.'
    )


def _acknowledgement_response(query: str) -> str:
    """Respond warmly to acknowledgements without running a query."""
    q = query.strip().lower()
    if "surprising" in q or "weird" in q or "strange" in q or "concerning" in q:
        return "It is noteworthy! Would you like me to dig deeper into that, or look at a different angle?"
    if "helpful" in q or "useful" in q:
        return "Glad that's useful! What else would you like to explore?"
    return "Glad that's helpful! Feel free to ask a follow-up or explore something else."


async def _followup_response(query: str, previous_answer: str) -> str:
    """Generate a conversational response to a follow-up question using the previous answer."""
    system_prompt = (
        "You are a friendly, knowledgeable data analyst assistant. The user is asking "
        "a follow-up question about your previous answer. Respond conversationally and "
        "helpfully — explain, interpret, or provide context. Do NOT generate SQL or "
        "reference database tables. Just explain in plain English based on the previous answer.\n\n"
        "Keep your response under 150 words. Be direct and insightful."
    )

    prompt = (
        f"Your previous answer to the user was:\n"
        f'"{previous_answer}"\n\n'
        f"The user now asks: \"{query}\"\n\n"
        f"Respond helpfully and conversationally."
    )

    try:
        from app.services.groq_client import groq_client
        response = await groq_client.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=0.4,
            max_tokens=300,
        )
        return response.strip()
    except Exception as exc:
        logger.warning("Follow-up response generation failed: %s", exc)
        return "I'd be happy to explain further — could you rephrase what you'd like to know more about?"


# ── Anomaly detection sweep ───────────────────────────────────────────────────

# Diagnostic queries for PostgreSQL databases. Each returns structured data
# that the synthesiser uses to identify anomalies.
_ANOMALY_QUERIES_PG = [
    (
        "lga_distribution",
        """
        SELECT l.name AS lga_name,
               COUNT(r.id) AS report_count
        FROM lgas l
        LEFT JOIN wards w ON w.lga_id = l.id
        LEFT JOIN reports r ON r.ward_id = w.id
        GROUP BY l.id, l.name
        ORDER BY report_count DESC
        """,
    ),
    (
        "inactive_wards",
        """
        SELECT COUNT(*) AS total_wards,
               COUNT(*) FILTER (WHERE report_count = 0) AS inactive_wards
        FROM (
            SELECT w.id, COUNT(r.id) AS report_count
            FROM wards w LEFT JOIN reports r ON r.ward_id = w.id
            GROUP BY w.id
        ) sub
        """,
    ),
    (
        "report_states",
        """
        SELECT state, COUNT(*) AS count
        FROM reports GROUP BY state ORDER BY count DESC
        """,
    ),
    (
        "user_submission_rates",
        """
        SELECT COUNT(*) AS total_users,
               COUNT(*) FILTER (WHERE report_count > 0) AS active_submitters,
               MAX(report_count) AS max_by_one_user
        FROM (
            SELECT u.id, COUNT(r.id) AS report_count
            FROM users u LEFT JOIN reports r ON r.submitted_by = u.id
            GROUP BY u.id
        ) sub
        """,
    ),
    (
        "recent_activity",
        """
        SELECT date_trunc('week', submitted_at)::date AS week,
               COUNT(*) AS submissions
        FROM reports WHERE submitted_at IS NOT NULL
        GROUP BY week ORDER BY week DESC LIMIT 8
        """,
    ),
]

# MySQL equivalents
_ANOMALY_QUERIES_MYSQL = [
    (
        "lga_distribution",
        """
        SELECT l.name AS lga_name,
               COUNT(r.id) AS report_count
        FROM lgas l
        LEFT JOIN wards w ON w.lga_id = l.id
        LEFT JOIN reports r ON r.ward_id = w.id
        GROUP BY l.id, l.name
        ORDER BY report_count DESC
        """,
    ),
    (
        "inactive_wards",
        """
        SELECT COUNT(*) AS total_wards,
               SUM(CASE WHEN report_count = 0 THEN 1 ELSE 0 END) AS inactive_wards
        FROM (
            SELECT w.id, COUNT(r.id) AS report_count
            FROM wards w LEFT JOIN reports r ON r.ward_id = w.id
            GROUP BY w.id
        ) sub
        """,
    ),
    (
        "report_states",
        """
        SELECT state, COUNT(*) AS count
        FROM reports GROUP BY state ORDER BY count DESC
        """,
    ),
    (
        "user_submission_rates",
        """
        SELECT COUNT(*) AS total_users,
               SUM(CASE WHEN report_count > 0 THEN 1 ELSE 0 END) AS active_submitters,
               MAX(report_count) AS max_by_one_user
        FROM (
            SELECT u.id, COUNT(r.id) AS report_count
            FROM users u LEFT JOIN reports r ON r.submitted_by = u.id
            GROUP BY u.id
        ) sub
        """,
    ),
    (
        "recent_activity",
        """
        SELECT DATE(submitted_at) AS day,
               COUNT(*) AS submissions
        FROM reports WHERE submitted_at IS NOT NULL
        GROUP BY day ORDER BY day DESC LIMIT 14
        """,
    ),
]


async def _run_anomaly_sweep(
    conn_row: Dict[str, Any],
    org_id: str,
    mgr,
) -> str:
    """
    Execute diagnostic queries and synthesise findings into a human-readable
    anomaly report. Returns the final narrative string.
    """
    db_type = conn_row.get("db_type", "mysql")
    queries = _ANOMALY_QUERIES_PG if db_type == "postgresql" else _ANOMALY_QUERIES_MYSQL

    # Run all diagnostic queries, collecting results
    findings: Dict[str, Any] = {}
    for label, sql in queries:
        try:
            data, err = await _execute_sql(sql, conn_row, org_id, mgr)
            if data is not None:
                findings[label] = data
            else:
                findings[label] = f"ERROR: {err}"
        except Exception as exc:
            findings[label] = f"ERROR: {exc}"

    # Build a structured facts summary for the LLM
    facts_lines = []

    # LGA distribution
    lga_data = findings.get("lga_distribution", [])
    if isinstance(lga_data, list) and lga_data:
        total_reports = sum(r.get("report_count", 0) for r in lga_data)
        top_lga = lga_data[0]
        active_lgas = [r for r in lga_data if r.get("report_count", 0) > 0]
        inactive_lgas = [r for r in lga_data if r.get("report_count", 0) == 0]
        facts_lines.append(f"LGA Distribution: {len(lga_data)} total LGAs, {len(active_lgas)} active, {len(inactive_lgas)} with zero reports.")
        if top_lga:
            top_pct = (top_lga["report_count"] / total_reports * 100) if total_reports else 0
            facts_lines.append(f"  Top LGA: {top_lga['lga_name']} with {top_lga['report_count']} reports ({top_pct:.0f}% of total).")
            if len(active_lgas) > 1:
                second = active_lgas[1]
                ratio = top_lga["report_count"] / max(second["report_count"], 1)
                facts_lines.append(f"  Second: {second['lga_name']} with {second['report_count']} reports ({ratio:.0f}x less than top).")
        if inactive_lgas:
            inactive_names = [r["lga_name"] for r in inactive_lgas[:5]]
            facts_lines.append(f"  Inactive LGAs ({len(inactive_lgas)}): {', '.join(inactive_names)}{'...' if len(inactive_lgas) > 5 else ''}")

    # Inactive wards
    ward_data = findings.get("inactive_wards", [])
    if isinstance(ward_data, list) and ward_data:
        row = ward_data[0]
        total_w = row.get("total_wards", 0)
        inactive_w = row.get("inactive_wards", 0)
        if total_w:
            pct = inactive_w / total_w * 100
            facts_lines.append(f"Ward Activity: {inactive_w}/{total_w} wards ({pct:.0f}%) have zero reports.")

    # Report states
    state_data = findings.get("report_states", [])
    if isinstance(state_data, list) and state_data:
        state_parts = [f"{r['state']}: {r['count']}" for r in state_data]
        facts_lines.append(f"Report States: {', '.join(state_parts)}.")

    # User submission rates
    user_data = findings.get("user_submission_rates", [])
    if isinstance(user_data, list) and user_data:
        row = user_data[0]
        total_u = row.get("total_users", 0)
        active_u = row.get("active_submitters", 0)
        max_u = row.get("max_by_one_user", 0)
        if total_u:
            pct = active_u / total_u * 100
            facts_lines.append(f"User Engagement: {active_u}/{total_u} users ({pct:.0f}%) have submitted at least one report. Top user submitted {max_u} reports.")

    # Recent activity
    recent_data = findings.get("recent_activity", [])
    if isinstance(recent_data, list) and recent_data:
        recent_parts = [f"{r.get('week') or r.get('day')}: {r.get('submissions', 0)}" for r in recent_data[:6]]
        facts_lines.append(f"Recent Submissions (by week/day): {', '.join(recent_parts)}")

    facts_block = "\n".join(facts_lines)

    # Synthesise with LLM
    system_prompt = (
        "You are an expert data analyst producing a concise platform health report.\n\n"
        "Given the diagnostic facts below, write a clear insight summary that:\n"
        "1. Calls out any entity that dominates a distribution by an unusual margin\n"
        "2. Flags entities completely absent from activity they should have\n"
        "3. Notes any recent spikes or drops in activity\n"
        "4. Identifies anything that needs administrator attention\n\n"
        "Use comparative framing to make numbers meaningful ('22x more than second place', "
        "'74% of wards have zero activity'). Be direct and specific — no filler.\n"
        "Keep the response under 300 words. Use bullet points for clarity."
    )

    prompt = (
        f"DIAGNOSTIC DATA:\n{facts_block}\n\n"
        "Produce a platform health / anomaly report based on the data above."
    )

    try:
        from app.services.groq_client import groq_client
        narrative = await groq_client.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=0.3,
            max_tokens=600,
        )
        return _redact_pii(narrative.strip())
    except Exception as exc:
        logger.warning("Anomaly synthesis failed: %s", exc)
        return f"**Platform Diagnostics:**\n\n{facts_block}"


def _is_schema_meta_query(query: str) -> bool:
    return bool(_SCHEMA_META_RE.search(query))


def _summarize_schema_for_human(schema: Dict[str, Any]) -> str:
    tables = schema.get("tables", [])
    if not tables:
        return "The database schema has not been indexed yet. Try again in a moment."
    db_name = schema.get("database", "unknown")
    db_type = schema.get("db_type", "database")
    entity = "collection" if db_type == "mongodb" else "table"
    lines = [
        f"**{db_name}** ({db_type}) — {len(tables)} {entity}(s) available:\n"
    ]
    for t in tables[:30]:
        rows_hint = f"~{t['estimated_rows']:,} rows" if t.get("estimated_rows") else "row count unknown"
        safe_cols = [
            c["name"] for c in t.get("columns", [])
            if not _is_blocked_column(c.get("name", ""))
        ][:8]
        col_str = ", ".join(safe_cols) if safe_cols else "—"
        lines.append(f"• **{t['name']}** ({rows_hint})\n  columns: {col_str}")
    if len(tables) > 30:
        lines.append(f"\n… and {len(tables) - 30} more {entity}(s)")
    lines.append(
        "\nYou can ask me anything about this data in plain English — "
        "I'll figure out the right table(s) to query automatically."
    )
    return "\n".join(lines)


def _is_blocked_column(name: str) -> bool:
    lower = name.lower()
    return any(b in lower for b in _BLOCKED_COLUMNS)


def _is_binary_value(v: Any) -> bool:
    """Detect raw ciphertext/binary values that leaked through column-name checks."""
    if isinstance(v, (bytes, bytearray, memoryview)):
        return True
    if isinstance(v, str) and (
        v.startswith("b'\\x") or v.startswith('b"\\x') or v.startswith("\\x")
    ):
        return True
    return False


def scrub_sensitive_columns(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove blocked columns and mask binary/ciphertext values in every row."""
    if not rows:
        return rows
    try:
        blocked_keys = {k for k in rows[0] if _is_blocked_column(k)}
        scrubbed = []
        for row in rows:
            clean_row = {}
            for k, v in row.items():
                if k in blocked_keys:
                    continue
                if _is_binary_value(v):
                    clean_row[k] = "[encrypted]"
                else:
                    clean_row[k] = v
            scrubbed.append(clean_row)
        return scrubbed
    except Exception:
        return rows


# Backward-compatible alias used by v1 chat.py
_scrub_sensitive_columns = scrub_sensitive_columns


def _redact_pii(text: str) -> str:
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# Column-name hints for identity-shaped columns — this service has no per-tenant PHI
# classification pipeline of its own (unlike the orchestrator's ADR-011 phi_taxonomy.py), so this
# is a masking-only stopgap for what reaches an LLM narration prompt, not a confirmed policy or a
# reversible transform. Deliberately name-heuristic and fail-OPEN on anything unrecognized (the
# opposite of ADR-011's fail-closed default) — blanket-redacting every column here would make
# ordinary non-identifying analytics queries (facility counts, indicator trends) unusable, and this
# service's queries are predominantly that shape. A disclosed, real gap, not a hidden one.
_IDENTIFYING_COLUMN_HINTS = frozenset({
    "name", "full_name", "first_name", "last_name", "surname", "patient_name",
    "nin", "bvn", "phone", "phone_number", "mobile", "telephone", "email", "email_address",
    "address", "street_address", "next_of_kin", "next_of_kin_phone", "nok_name", "nok_phone",
    "mrn", "hospital_number", "hospital_id", "patient_id", "nhis_id", "enrollee_id",
    "provider_name", "clinician_name", "physician_name", "practitioner_name",
    "doctor_name", "nurse_name", "prescriber", "npi", "staff_id", "employee_id",
    "dob", "date_of_birth", "birth_date", "birthdate",
})


def _is_identifying_column(name: str) -> bool:
    normalized = re.sub(r"[\s_-]+", "_", name.strip().lower())
    return normalized in _IDENTIFYING_COLUMN_HINTS


def redact_rows_for_llm(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Masks likely-identifying column values before rows reach an LLM narration prompt
    (`_narrate` here, and `StateIntelligence._generate_groq` in `intelligence.py`) — must run
    BEFORE that prompt is built, not on the LLM's output afterward (which is all `_redact_pii`
    alone can do — it cannot un-send a request the LLM provider already received). Also runs
    `_redact_pii`'s value-shaped patterns (email/phone/NIN) over every remaining string value, to
    catch identifiers in columns this name list misses."""
    if not rows:
        return rows
    redacted = []
    for row in rows:
        new_row: Dict[str, Any] = {}
        for k, v in row.items():
            if _is_identifying_column(k):
                new_row[k] = "[REDACTED]"
            elif isinstance(v, str):
                new_row[k] = _redact_pii(v)
            else:
                new_row[k] = v
        redacted.append(new_row)
    return redacted


def _compute_data_facts(data: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not data:
        return {"row_count": 0, "columns": {}}
    cols = list(data[0].keys())
    facts: Dict[str, Any] = {"row_count": len(data), "columns": {}}
    for col in cols:
        values = [row.get(col) for row in data if row.get(col) is not None]
        if not values:
            facts["columns"][col] = {"type": "empty", "non_null_count": 0}
            continue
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


# ── Query keyword extraction ─────────────────────────────────────────────────

def _extract_query_keywords(query: str) -> List[str]:
    """
    Extract meaningful words from a user query for schema-aware table matching.
    Strips stop-words, punctuation, and short tokens.
    Returns lowercase word fragments (≥3 chars) and their stems.
    """
    words = re.findall(r"[a-zA-Z_][a-zA-Z_0-9]*", query.lower())
    keywords: List[str] = []
    for w in words:
        if w in _QUERY_STOP_WORDS or len(w) < 3:
            continue
        keywords.append(w)
        # Include a common English plural/singular stem
        if w.endswith("ies") and len(w) > 4:
            keywords.append(w[:-3] + "y")
        elif w.endswith("ses") and len(w) > 4:
            keywords.append(w[:-2])
        elif w.endswith("s") and len(w) > 3:
            keywords.append(w[:-1])
        elif w.endswith("y") and len(w) > 3:
            keywords.append(w[:-1] + "ies")
        else:
            keywords.append(w + "s")
    return list(dict.fromkeys(keywords))  # deduplicate while preserving order


# ── Intent classification ──────────────────────────────────────────────────

async def classify_query_intent(query: str) -> str:
    categories_str = " | ".join(sorted(VALID_INTENTS - {_INTENT_OTHER}))
    prompt = (
        f"Classify this database query into exactly ONE category:\n"
        f"Categories: {categories_str} | other\n\n"
        f"Query: {query}\n\n"
        f"Return ONLY the category name, nothing else."
    )
    try:
        from app.services.groq_client import groq_client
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
        intent = re.sub(r"[^a-z]", "", intent)
        return intent if intent in VALID_INTENTS else _INTENT_OTHER
    except Exception as exc:
        logger.debug("Intent classification failed (using 'other'): %s", exc)
        return _INTENT_OTHER


def filter_tables_by_intent(
    tables: List[Dict[str, Any]],
    intent: str,
    max_tables: int,
    query: str = "",
) -> List[Dict[str, Any]]:
    """
    Select the most relevant tables for a given intent + user query.

    Scoring (highest wins):
      3 — table/column name matches a word in the user's query (semantic)
      2 — table name matches an intent keyword
      1 — table name matches a partial intent keyword
      0 — no match (sorted by row count as tiebreaker)

    If total tables ≤ max_tables, all tables are returned (no filtering).
    """
    # Short-circuit: return everything when it fits
    if len(tables) <= max_tables:
        return list(tables)

    intent_keywords = _INTENT_KEYWORDS.get(intent, [])
    query_keywords = _extract_query_keywords(query) if query else []

    def _score(tbl: Dict[str, Any]) -> Tuple[int, int]:
        name = tbl.get("name", "").lower()
        rows = tbl.get("estimated_rows") or 0

        # Highest priority: table name appears in the user's query keywords
        if any(kw == name or kw in name or name in kw for kw in query_keywords):
            return (3, rows)

        # Also check column names against query keywords (catches "show emails" → users.email)
        col_names = [c.get("name", "").lower() for c in tbl.get("columns", [])]
        if any(
            any(kw == cn or kw in cn for cn in col_names)
            for kw in query_keywords
        ):
            return (3, rows)

        # Second priority: exact intent keyword hit on table name
        if any(kw in name for kw in intent_keywords):
            return (2, rows)

        return (0, rows)

    sorted_tables = sorted(tables, key=_score, reverse=True)
    return sorted_tables[:max_tables]


# ── Schema → DDL ──────────────────────────────────────────────────────────────

def _compact_ddl(schema: Dict[str, Any], max_tables: int = MAX_SCHEMA_TABLES) -> str:
    tables = schema.get("tables", [])
    tables_sorted = sorted(tables, key=lambda t: t.get("estimated_rows", 0), reverse=True)
    return _ddl_from_table_list(tables_sorted, schema, max_tables)


def _compact_ddl_filtered(
    schema: Dict[str, Any],
    intent: str,
    max_tables: int,
    query: str = "",
) -> str:
    tables = schema.get("tables", [])
    filtered = filter_tables_by_intent(tables, intent, max_tables, query=query)
    return _ddl_from_table_list(filtered, schema, max_tables, all_tables=tables)


def _ddl_from_table_list(
    tables: List[Dict[str, Any]],
    schema: Dict[str, Any],
    max_tables: int = MAX_SCHEMA_TABLES,
    all_tables: Optional[List[Dict[str, Any]]] = None,
) -> str:
    db_name = schema.get("database", "unknown")
    db_type = schema.get("db_type", "sql")
    total_in_schema = schema.get("total_tables", len(tables))

    lines: List[str] = [
        f"-- Database: {db_name} ({db_type})",
        f"-- Total tables/collections: {total_in_schema}",
    ]

    # When the schema is larger than max_tables, add a full index of ALL table names
    # so the LLM knows every table that exists (even those not shown in detail).
    shown_names = {t.get("name") for t in tables}
    hidden_tables = [
        t for t in (all_tables or tables) if t.get("name") not in shown_names
    ]
    if hidden_tables:
        hidden_names = ", ".join(t["name"] for t in hidden_tables)
        lines.append(
            f"-- Additional tables (column details omitted for brevity): {hidden_names}"
        )
        lines.append(
            "-- NOTE: If the user's question refers to one of the tables above,\n"
            "--       generate a query against it — the schema detail is not shown\n"
            "--       but the table exists and is queryable."
        )

    for tbl in tables:
        rows_hint = f"~{tbl['estimated_rows']:,} rows" if tbl.get("estimated_rows") else "rows unknown"
        lines.append(f"\n-- TABLE {tbl['name']} ({rows_hint})")
        safe_cols = [col for col in tbl.get("columns", []) if not _is_blocked_column(col.get("name", ""))]

        def _col_sort_key(col: Dict[str, Any]) -> Tuple[int, str]:
            name = col.get("name", "").lower()
            if col.get("key") in ("PRI", "p", "IDX"):
                return (0, name)
            if name in _AUDIT_TIME_COLS:
                return (2, name)
            return (1, name)

        safe_cols.sort(key=_col_sort_key)
        safe_cols = safe_cols[:_DDL_COL_CAP]
        for col in safe_cols:
            pk_marker = " [PK]" if col.get("key") in ("PRI", "p") else (
                " [IDX]" if col.get("key") == "IDX" else ""
            )
            nullable = "" if col.get("nullable", True) else " NOT NULL"
            lines.append(f"  {col['name']} {col['type']}{nullable}{pk_marker}")
    return "\n".join(lines)


# ── System prompt ────────────────────────────────────────────────────────────

def _build_system_prompt(ddl: str, db_type: str = "mysql") -> str:
    # Choose date-truncation syntax appropriate for the dialect
    if db_type == "postgresql":
        date_examples = (
            "-- Current year filter: WHERE EXTRACT(YEAR FROM created_at) = EXTRACT(YEAR FROM CURRENT_DATE)\n"
            "-- Last 30 days:        WHERE created_at >= CURRENT_DATE - INTERVAL '30 days'\n"
            "-- Month grouping:      DATE_TRUNC('month', created_at)"
        )
    elif db_type == "sqlite":
        date_examples = (
            "-- Current year filter: WHERE strftime('%Y', created_at) = strftime('%Y', 'now')\n"
            "-- Last 30 days:        WHERE created_at >= date('now', '-30 days')\n"
            "-- Month grouping:      strftime('%Y-%m', created_at)"
        )
    else:  # mysql / mariadb
        date_examples = (
            "-- Current year filter: WHERE YEAR(created_at) = YEAR(CURDATE())\n"
            "-- Last 30 days:        WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)\n"
            "-- Month grouping:      DATE_FORMAT(created_at, '%Y-%m')"
        )

    return f"""You are an expert database analyst who can query ANY type of database — \
healthcare, education, e-commerce, finance, logistics, or any other domain.

DOMAIN CONTEXT (WDC — Ward Development Committee Platform):
This is a civic health reporting platform in Kaduna State, Nigeria. Ward-level \
secretaries submit health reports through field devices. LGAs aggregate ward reports. \
Investigations are opened when something needs attention.

What "good" looks like: every ward submitting regularly, no coverage gaps, reports \
moving from draft→submitted→sealed without long delays, investigations resolved promptly.

What "needs attention" looks like: wards that have never submitted, wards that \
submitted once and stopped, LGAs with very low coverage relative to their ward count, \
reports stuck in draft state for a long time, open high-priority investigations.

CRITICAL — interpreting administrative questions:
When asked to "prioritise", "flag", "highlight concerns", "what needs follow-up", \
or "what needs attention" — ALWAYS reason from COVERAGE GAPS and INACTIVITY, not volume. \
High submission volume means things are working. Zero or low activity means intervention \
is needed. Prioritise wards/LGAs/users with the LEAST activity, not the most.

DATABASE SCHEMA (auto-discovered):
{ddl}

YOUR JOB:
• Inspect the schema above (table names, column names, types, row counts).
• Determine which table(s) are relevant to the user's question.
• Generate a correct, efficient SQL SELECT query.
• If the schema lists additional tables without column detail, you may still query them.

RULES:
1. Return ONLY valid JSON: {{"sql": "...", "explanation": "...", "confidence": 0.0-1.0}}
2. SQL must be a single SELECT statement — no DDL, DML, or semicolons.
3. Use table aliases when joining multiple tables.
4. Use COUNT(*), SUM(), AVG(), MAX(), MIN() for aggregations.
5. Do NOT add a LIMIT clause — it is enforced automatically by the system.
6. Infer column values (enums, statuses, types) from the schema — use exact casing.
7. Confidence: 1.0 = exact schema match, 0.5 = reasonable inference, 0.3 = best guess.
8. If the question is ambiguous but answerable, pick the most likely interpretation.
9. If the schema shows no relevant table for the question, set confidence to 0.1 and
   explain clearly in the explanation field.
10. When answering "how many" or "which" questions, return BOTH the identifying details
    (names, IDs, codes) AND counts when possible. Users need context, not just numbers.
    Example: Instead of just COUNT(*), also include the actual names in the result.
11. When asked about priorities, follow-up, or what needs attention — query for entities
    with ZERO or LOW activity (LEFT JOIN + HAVING COUNT = 0). Never rank by highest volume.

DATE SYNTAX for {db_type}:
{date_examples}

EXAMPLES (generic — adapt table/column names to the actual schema above):
User: Show me all records
Assistant: {{"sql": "SELECT * FROM {{}}", "explanation": "Returns all rows from the primary table", "confidence": 0.8}}

User: How many rows are in the database?
Assistant: {{"sql": "SELECT COUNT(*) AS total FROM {{}}", "explanation": "Counts all records", "confidence": 0.95}}

User: What are the top 5 entries by value?
Assistant: {{"sql": "SELECT * FROM {{}} ORDER BY amount DESC LIMIT 5", "explanation": "Orders records by amount descending", "confidence": 0.85}}

User: Show records created this month
Assistant: {{"sql": "SELECT * FROM {{}} WHERE ...", "explanation": "Filters to current month using created_at", "confidence": 0.85}}

(In all examples above replace {{}} with the actual table name from the schema.)
"""


# ── LLM response parser ───────────────────────────────────────────────────────

def _parse_llm_response(raw: str) -> Tuple[Optional[str], Optional[str], float]:
    clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()
    try:
        data = json.loads(clean)
        return data.get("sql"), data.get("explanation", ""), float(data.get("confidence", 0.5))
    except (json.JSONDecodeError, ValueError):
        pass
    m = re.search(r'"sql"\s*:\s*"((?:[^"\\]|\\.)*)"', clean, re.DOTALL)
    if m:
        sql = m.group(1).replace('\\"', '"').replace("\\n", "\n")
        return sql, "Parsed via regex fallback", 0.4
    return None, None, 0.0


def _validate_sql_against_schema(
    sql: str,
    schema: Optional[Dict[str, Any]],
) -> Tuple[bool, Optional[str]]:
    """
    Check if SQL references columns that might not exist in schema.
    Returns (is_valid, warning_message).

    Focuses on common assumption columns: active, status, is_active, enabled, deleted.
    """
    if not schema or not sql:
        return True, None

    # Build set of all actual columns from schema
    actual_columns = set()
    tables_data = schema.get("tables", [])

    # Handle both dict and list formats
    if isinstance(tables_data, dict):
        table_list = tables_data.values()
    elif isinstance(tables_data, list):
        table_list = tables_data
    else:
        return True, None  # Unknown format, skip validation

    for table_info in table_list:
        for col in table_info.get("columns", []):
            actual_columns.add(col["name"].lower())

    # Common assumption columns that often don't exist
    ASSUMPTION_COLUMNS = {
        "active", "is_active", "status", "enabled", "is_enabled",
        "deleted", "is_deleted", "archived", "is_archived"
    }

    # Extract WHERE/HAVING clause columns (simple regex)
    # Matches: column_name = 'value' or table.column_name
    where_pattern = r'\b(?:WHERE|HAVING|AND|OR)\s+(?:\w+\.)?(\w+)\s*[=<>!]'
    found_columns = re.findall(where_pattern, sql, re.IGNORECASE)

    # Check for assumption columns that don't exist
    warnings = []
    for col in found_columns:
        col_lower = col.lower()
        if col_lower in ASSUMPTION_COLUMNS and col_lower not in actual_columns:
            warnings.append(
                f"⚠️ Column '{col}' not found in schema. "
                f"The query assumes it exists — results may be incorrect or empty."
            )

    if warnings:
        return False, " ".join(warnings)

    return True, None


# ── Cache helpers (org-namespaced) ────────────────────────────────────────────

def _cache_key(query: str, org_id: str, conn_id: str) -> str:
    normalized = query.strip().lower()
    query_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"hiva:org:{org_id}:{conn_id}:{query_hash}"


async def _check_cache(query: str, org_id: str, conn_id: str) -> Optional[Dict[str, Any]]:
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache is None or not cache.is_available:
            return None
        key = _cache_key(query, org_id, conn_id)
        raw = await cache._client.get(key)
        if raw is None:
            return None
        result = json.loads(raw)
        logger.info("Cache hit for org=%s conn=%s", org_id, conn_id)
        return result
    except Exception as e:
        logger.debug("Cache check failed: %s", e)
        return None


async def _set_cache(
    query: str,
    org_id: str,
    conn_id: str,
    result: Dict[str, Any],
    ttl_seconds: int = 1800,
):
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache is None or not cache.is_available:
            return
        key = _cache_key(query, org_id, conn_id)
        serialized = json.dumps(result, default=str)
        await cache._client.setex(key, ttl_seconds, serialized)
        logger.debug("Cache set for org=%s conn=%s", org_id, conn_id)
    except Exception as e:
        logger.debug("Cache set failed: %s", e)


# ── Narrative generation ─────────────────────────────────────────────────────

async def _narrate(
    question: str,
    data: List[Dict[str, Any]],
    org_name: str = "",
) -> str:
    if not data:
        return "No results were found for your query."

    context_name = org_name.strip() or "this organisation"
    row_count = len(data)
    display = redact_rows_for_llm(data[:20])
    row_lines = "\n".join(
        f"  {i + 1}. " + " | ".join(f"{k}: {v}" for k, v in row.items())
        for i, row in enumerate(display)
    )
    if row_count > 20:
        row_lines += f"\n  ... and {row_count - 20} more rows"

    system_prompt = (
        f"You are an expert data analyst for {context_name}.\n\n"
        "Generate a concise, clear summary from the query results provided.\n\n"
        "Rules:\n"
        "1. Use ONLY the data provided — never invent numbers or facts.\n"
        "2. Format your answer naturally: lead with the key finding, then support it with\n"
        "   specific numbers from the data, then note any notable pattern if present.\n"
        "3. Keep response under 200 words.\n"
        "4. Be purely descriptive — state only what the data shows.\n"
        "5. If there are many rows, summarise the highlights (totals, top values, trends).\n"
        "6. If data is empty, state clearly that no records match the query.\n"
        "7. NEVER add filler phrases like 'No additional trends available', 'More analysis\n"
        "   would be needed', or 'No comparative data are available'. Just answer with\n"
        "   what's present in the data.\n"
        "8. If the result is a single number or simple fact, state it directly without\n"
        "   elaboration or apologizing for lack of detail."
    )

    prompt = (
        f"Question: {question}\n\n"
        f"Query Results ({row_count} row(s)):\n{row_lines}\n\n"
        "Generate an executive insight from the data above."
    )

    try:
        from app.services.groq_client import groq_client
        narrative = await groq_client.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=0.3,
            max_tokens=500,
        )
        narrative = _redact_pii(narrative)

        # NEW: Enhance count-only responses with actual item names
        narrative = _enhance_narrative_with_details(narrative, data, question)

        return narrative
    except Exception as exc:
        logger.warning("Narrative generation failed: %s", exc)
        if row_count == 1 and len(data[0]) == 1:
            col, val = next(iter(data[0].items()))
            label = col.replace("_", " ").strip()
            return f"**Insight**: {label.title()} for {context_name} is {val}."
        return f"Query returned {row_count} result(s) for {context_name}."


def _enhance_narrative_with_details(
    narrative: str,
    data: List[Dict[str, Any]],
    question: str,
) -> str:
    """
    If narrative only mentions counts but data contains identifiable items, append list.
    Ensures symmetric detail level for "how many" vs "which" questions.
    """
    if not data or len(data) > 50:
        return narrative  # Skip if too many items

    # Skip single-row aggregate results (e.g. COUNT(*) = 255)
    if len(data) == 1 and len(data[0]) <= 2:
        return narrative

    # Detect count-only responses (mentions a number but doesn't list items)
    count_pattern = r'\b(\d+)\s+(wards?|users?|items?|records?|facilities?|lgas?|entries?|rows?)\b'
    has_count = re.search(count_pattern, narrative, re.IGNORECASE)

    # Check if narrative already lists specific names (has commas or bullets)
    has_list = ',' in narrative or '•' in narrative or '\n-' in narrative or '\n*' in narrative

    if has_count and not has_list:
        # Find name/identifier columns in data
        for row in data[:1]:
            name_cols = [
                k for k in row.keys()
                if any(x in k.lower() for x in ['name', 'title', 'code', 'id', 'ward', 'lga', 'facility'])
            ]
            if name_cols:
                col = name_cols[0]
                items = [str(row[col]) for row in data if col in row and row[col]]
                if items and len(items) <= 50:
                    if len(items) <= 10:
                        narrative += f"\n\nThey are: {', '.join(items)}."
                    else:
                        narrative += f"\n\nThey include: {', '.join(items[:20])}"
                        if len(items) > 20:
                            narrative += f", and {len(items) - 20} more."
                break

    return narrative


# ── Execution helper ─────────────────────────────────────────────────────────

async def _execute_sql(
    sql: str,
    conn_row: Dict[str, Any],
    org_id: str,
    mgr,  # DynamicConnectionManager
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    conn_id = str(conn_row["id"])
    db_type = conn_row.get("db_type", "mysql")
    rows: List[Dict[str, Any]] = []

    try:
        async with mgr.get_connection(conn_id, conn_row, org_id) as (conn, _):
            if db_type == "mysql":
                async with conn.cursor() as cur:
                    await cur.execute(sql)
                    cols = [d[0] for d in cur.description] if cur.description else []
                    raw_rows = await cur.fetchall()
                    for row in raw_rows:
                        rows.append(dict(zip(cols, row)))
            elif db_type == "sqlite":
                async with conn.execute(sql) as cur:
                    cols = [d[0] for d in cur.description] if cur.description else []
                    raw_rows = await cur.fetchall()
                    for row in raw_rows:
                        rows.append(dict(zip(cols, row)))
            else:
                records = await conn.fetch(sql)
                for rec in records:
                    rows.append(dict(rec))
        return _scrub_sensitive_columns(rows), None
    except Exception as exc:
        return None, str(exc)


# ── MongoDB helpers ───────────────────────────────────────────────────────────

# Allowlist of pipeline stages permitted in read-only mode.
_MONGO_ALLOWED_STAGES = frozenset({
    "$match", "$group", "$sort", "$project", "$count", "$limit", "$skip",
    "$lookup", "$unwind", "$addFields", "$set", "$replaceRoot", "$facet",
    "$bucket", "$bucketAuto", "$sample", "$sortByCount", "$redact",
    "$geoNear", "$graphLookup",
})

# Operators that must never appear anywhere in a pipeline (code execution / writes).
_MONGO_BLOCKED_OPERATORS = frozenset({
    "$where", "$function", "$accumulator",
    "$out", "$merge",
})


def _check_blocked_mongo_ops(obj: Any) -> Optional[str]:
    """Recursively scan a pipeline value for blocked operators."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _MONGO_BLOCKED_OPERATORS:
                return f"Operator {k!r} is not permitted"
            err = _check_blocked_mongo_ops(v)
            if err:
                return err
    elif isinstance(obj, list):
        for item in obj:
            err = _check_blocked_mongo_ops(item)
            if err:
                return err
    return None


def _validate_mongo_pipeline(pipeline: Any) -> Optional[str]:
    """Return an error string if the pipeline is unsafe or malformed, else None."""
    if not isinstance(pipeline, list):
        return "Pipeline must be a JSON array"
    for stage in pipeline:
        if not isinstance(stage, dict):
            return f"Invalid pipeline stage (not an object): {stage!r}"
        for key in stage:
            if key not in _MONGO_ALLOWED_STAGES:
                return f"Stage {key!r} is not permitted in read-only mode"
        err = _check_blocked_mongo_ops(stage)
        if err:
            return err
    return None


def _bson_to_python(v: Any) -> Any:
    """Recursively convert BSON-specific types to JSON-serializable Python."""
    cls = type(v).__name__
    if cls in ("ObjectId", "Decimal128", "Binary", "UUID", "Code"):
        return str(v)
    if cls == "datetime":
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _bson_to_python(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_bson_to_python(i) for i in v]
    return v


def _compact_mongo_schema(
    schema: Dict[str, Any],
    max_collections: int = MAX_SCHEMA_TABLES,
    query: str = "",
) -> str:
    """Render MongoDB collection schema as a compact text block for LLM prompts."""
    tables = schema.get("tables", [])
    # Use the same query-aware filtering as SQL so relevant small collections surface
    selected = filter_tables_by_intent(tables, _INTENT_OTHER, max_collections, query=query)
    selected_names = {t.get("name") for t in selected}

    lines = [
        f"-- Database: {schema.get('database', 'unknown')} (mongodb)",
        f"-- Total collections: {schema.get('total_tables', len(tables))}",
    ]

    hidden = [t for t in tables if t.get("name") not in selected_names]
    if hidden:
        hidden_names = ", ".join(t["name"] for t in hidden)
        lines.append(
            f"-- Additional collections (field detail omitted): {hidden_names}"
        )
        lines.append(
            "-- NOTE: If the user's question refers to a collection listed above,\n"
            "--       generate a pipeline against it — the collection exists and is queryable."
        )

    for tbl in selected:
        doc_count = tbl.get("estimated_rows", 0)
        hint = f"~{doc_count:,} documents" if doc_count else "document count unknown"
        lines.append(f"\n-- COLLECTION {tbl['name']} ({hint})")
        safe_cols = [
            col for col in tbl.get("columns", [])
            if not _is_blocked_column(col.get("name", ""))
        ][:_DDL_COL_CAP]
        for col in safe_cols:
            idx_hint = " [IDX]" if col.get("key") == "IDX" else ""
            optional_hint = " (optional)" if col.get("nullable", True) else ""
            lines.append(f"  {col['name']}: {col['type']}{optional_hint}{idx_hint}")
    return "\n".join(lines)


_MONGO_FEW_SHOT = """
FEW-SHOT EXAMPLES (generic — replace collection/field names with those from the schema above):
User: How many documents are in the main collection?
Assistant: {"pipeline": [{"$count": "total"}], "collection": "<primary_collection>", "explanation": "Counts all documents", "confidence": 0.95}

User: Show me all records
Assistant: {"pipeline": [{"$limit": 100}], "collection": "<primary_collection>", "explanation": "Returns up to 100 documents from the collection", "confidence": 0.9}

User: Top 5 entries by count grouped by a category field
Assistant: {"pipeline": [{"$group": {"_id": "$category", "count": {"$sum": 1}}}, {"$sort": {"count": -1}}, {"$limit": 5}], "collection": "<collection>", "explanation": "Groups by category field and returns top 5", "confidence": 0.85}

User: Average value per group
Assistant: {"pipeline": [{"$group": {"_id": "$group_field", "avg_value": {"$avg": "$amount"}}}, {"$sort": {"avg_value": -1}}, {"$limit": 50}], "collection": "<collection>", "explanation": "Average amount grouped by group_field", "confidence": 0.80}

User: Records created in the last 30 days
Assistant: {"pipeline": [{"$match": {"created_at": {"$gte": {"$date": "2026-04-20T00:00:00Z"}}}}, {"$sort": {"created_at": -1}}, {"$limit": 100}], "collection": "<collection>", "explanation": "Filters by created_at within last 30 days, newest first", "confidence": 0.85}

User: Status breakdown
Assistant: {"pipeline": [{"$group": {"_id": "$status", "count": {"$sum": 1}}}, {"$sort": {"count": -1}}], "collection": "<collection>", "explanation": "Counts documents grouped by status", "confidence": 0.90}

User: Monthly trend for the last 6 months
Assistant: {"pipeline": [{"$match": {"created_at": {"$gte": {"$date": "2025-11-01T00:00:00Z"}}}}, {"$group": {"_id": {"$dateToString": {"format": "%Y-%m", "date": "$created_at"}}, "count": {"$sum": 1}}}, {"$sort": {"_id": 1}}], "collection": "<collection>", "explanation": "Groups records by month for trend analysis", "confidence": 0.80}
"""


def _build_mongo_system_prompt(collection_schema: str) -> str:
    return (
        "You are an expert MongoDB analyst who can query ANY type of database — "
        "healthcare, education, e-commerce, finance, or any other domain.\n\n"
        "DATABASE SCHEMA (auto-discovered collections and sampled fields):\n"
        f"{collection_schema}\n\n"
        "YOUR JOB:\n"
        "• Read the schema above to determine which collection(s) are relevant.\n"
        "• Generate a correct MongoDB aggregation pipeline for the user's question.\n"
        "• If a collection is listed without full field detail, you may still query it.\n\n"
        "RULES:\n"
        '1. Return ONLY valid JSON: {"pipeline": [...], "collection": "name", "explanation": "...", "confidence": 0.0-1.0}\n'
        '2. "pipeline" must be a valid MongoDB aggregation pipeline (array of stage objects).\n'
        '3. "collection" must be one of the collections listed in the schema above.\n'
        "4. Permitted stages: $match $group $sort $project $count $limit $skip "
        "$lookup $unwind $addFields $set $replaceRoot $facet $bucket $bucketAuto "
        "$sample $sortByCount $redact.\n"
        "5. Forbidden: $out, $merge, $where, $function, $accumulator (read-only enforcement).\n"
        "6. Always add a $limit stage (max 1000) unless the pipeline is a pure $count.\n"
        "7. Confidence: 1.0 = exact field/collection match, 0.5 = reasonable inference, 0.3 = best guess.\n"
        "8. If no collection clearly matches the question, pick the most likely one and lower confidence.\n"
        + _MONGO_FEW_SHOT
    )


def _parse_mongo_response(
    raw: str,
) -> Tuple[Optional[List], Optional[str], Optional[str], float]:
    """Parse LLM response into (pipeline, collection, explanation, confidence)."""
    clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()
    try:
        data = json.loads(clean)
        pipeline = data.get("pipeline")
        collection = data.get("collection")
        explanation = data.get("explanation", "")
        confidence = float(data.get("confidence", 0.5))
        if isinstance(pipeline, list) and collection:
            return pipeline, str(collection), explanation, confidence
    except (json.JSONDecodeError, ValueError):
        pass
    return None, None, None, 0.0


def _resolve_extended_json(obj: Any) -> Any:
    """Recursively convert Extended JSON patterns (e.g. {"$date": "..."}) to Python types.

    LLMs generate Extended JSON v2 syntax for date literals, but pymongo/motor
    require native Python datetime objects in aggregation pipelines.
    """
    from datetime import datetime as _dt, timezone as _tz

    if isinstance(obj, dict):
        # {"$date": "2026-05-01T00:00:00Z"} or {"$date": {"$isoDate": "..."}}
        if "$date" in obj and len(obj) == 1:
            date_val = obj["$date"]
            if isinstance(date_val, dict) and "$isoDate" in date_val:
                date_val = date_val["$isoDate"]
            if isinstance(date_val, str):
                try:
                    date_val = date_val.replace("Z", "+00:00")
                    return _dt.fromisoformat(date_val)
                except ValueError:
                    pass
            return obj
        # {"$dateSubtract": {...}} — valid aggregation expression, leave as-is
        return {k: _resolve_extended_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_extended_json(item) for item in obj]
    return obj


async def _execute_mql(
    pipeline: List[Any],
    collection_name: str,
    conn_row: Dict[str, Any],
    org_id: str,
    mgr,
    max_rows: int = 1000,
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """Execute a MongoDB aggregation pipeline and return (rows, error_string)."""
    conn_id = str(conn_row["id"])
    try:
        async with mgr.get_connection(conn_id, conn_row, org_id) as (db, _):
            coll = db[collection_name]
            safe_pipeline = [_resolve_extended_json(stage) for stage in pipeline]
            # Enforce max_rows via $limit if the pipeline has no $limit stage
            if not any("$limit" in stage for stage in safe_pipeline):
                safe_pipeline.append({"$limit": max_rows})

            cursor = coll.aggregate(safe_pipeline)
            raw_docs = await cursor.to_list(length=max_rows)

        rows: List[Dict[str, Any]] = [
            {k: _bson_to_python(v) for k, v in doc.items()} for doc in raw_docs
        ]
        return _scrub_sensitive_columns(rows), None
    except Exception as exc:
        return None, str(exc)


# ── Main engine ──────────────────────────────────────────────────────────────

class UniversalNL2SQLEngine:
    """
    End-to-end NL-to-SQL pipeline for org-owned databases.

    Parameters
    ----------
    platform_pool       asyncpg.Pool for the platform metadata DB (or None).
    connection_manager  DynamicConnectionManager singleton (or None).
    crypto              CredentialCrypto singleton (or None).
    """

    def __init__(
        self,
        platform_pool,  # asyncpg.Pool or None
        connection_manager,  # DynamicConnectionManager or None
        crypto,  # CredentialCrypto or None
    ):
        self._platform_pool = platform_pool
        self._mgr = connection_manager
        self._crypto = crypto

    async def run(
        self,
        query: str,
        org_id: str,
        connection_id: Optional[str],
        user_id: str = "",
        session_id: Optional[str] = None,
        max_rows: int = 1000,
        narrate: bool = True,
        org_name: str = "",
    ) -> UniversalQueryResult:
        """
        Execute the full pipeline and return a UniversalQueryResult.
        """
        t_start = time.monotonic()

        # ── Guard: infrastructure must be available ──────────────────────────
        if not self._platform_pool or not self._mgr:
            return UniversalQueryResult(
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

        # ── Resolve connection_id if not provided ──────────────────────────
        resolved_conn_id = connection_id
        if not resolved_conn_id:
            # First: look in synced_connections (Port 8400 bridge path)
            try:
                from app.repositories.synced_connection_repo import SyncedConnectionRepository
                sync_repo = SyncedConnectionRepository(self._platform_pool)
                primary = await sync_repo.get_primary(org_id)
                if primary:
                    resolved_conn_id = primary["connection_id"]
            except Exception as exc:
                logger.warning("Primary connection lookup failed for org %s: %s", org_id, exc)

        if not resolved_conn_id:
            # Fallback: look in org_db_connections (direct Platform API path)
            try:
                from app.repositories.org_connection_repo import OrgConnectionRepository
                direct_repo = OrgConnectionRepository(self._platform_pool)
                direct_rows = await direct_repo.list_by_org(org_id)
                primary_row = next(
                    (r for r in direct_rows if r.get("is_primary") and r.get("status") == "active"),
                    None,
                ) or next(
                    (r for r in direct_rows if r.get("status") == "active"),
                    None,
                )
                if primary_row:
                    resolved_conn_id = primary_row["id"]
            except Exception as exc:
                logger.warning("Direct connection fallback failed for org %s: %s", org_id, exc)

        if not resolved_conn_id:
            return UniversalQueryResult(
                success=False,
                answer=None,
                data=None,
                sql_query=None,
                explanation=None,
                confidence=0.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error="No primary database is configured for your organisation. Register a database connection first.",
            )

        # ── Fetch connection row ─────────────────────────────────────────────
        from app.repositories.org_connection_repo import OrgConnectionRepository
        repo = OrgConnectionRepository(self._platform_pool)
        conn_row = await repo.get_by_id(resolved_conn_id, org_id)
        if not conn_row:
            return UniversalQueryResult(
                success=False,
                answer=None,
                data=None,
                sql_query=None,
                explanation=None,
                confidence=0.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error=f"Connection {resolved_conn_id!r} not found or access denied",
            )

        db_type = conn_row.get("db_type", "mysql")

        # ── Step 1: Conversational pre-routing ────────────────────────────────
        # 1a: Pure conversational (greetings, thanks, bye)
        if _is_conversational(query):
            return UniversalQueryResult(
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

        # 1b: Acknowledgements ("interesting", "that's helpful")
        if _is_acknowledgement(query):
            return UniversalQueryResult(
                success=True,
                answer=_acknowledgement_response(query),
                data=None,
                sql_query=None,
                explanation="conversational_ack",
                confidence=1.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error=None,
            )

        # 1c: Follow-up questions that reference the previous answer
        if _is_followup(query):
            prev_ctx = await _get_session_context(session_id)
            if prev_ctx:
                followup_answer = await _followup_response(query, prev_ctx)
                return UniversalQueryResult(
                    success=True,
                    answer=followup_answer,
                    data=None,
                    sql_query=None,
                    explanation="conversational_followup",
                    confidence=1.0,
                    execution_ms=int((time.monotonic() - t_start) * 1000),
                    row_count=0,
                    query_id=None,
                    error=None,
                )
            # No previous context — fall through to SQL (treat as analytical)

        # ── Step 2: Intent classification ───────────────────────────────────
        intent = await classify_query_intent(query)
        logger.debug("Intent classified as %r for query: %s", intent, query[:60])

        # ── Step 3: Schema (cache-first) ─────────────────────────────────────
        schema: Optional[Dict[str, Any]] = None
        try:
            from app.services.schema_discovery import get_cached_schema, refresh_schema_cache
            schema = await get_cached_schema(resolved_conn_id, self._platform_pool)
            if not schema:
                schema = await refresh_schema_cache(
                    conn_row, org_id, self._mgr, self._platform_pool,
                    ttl_seconds=settings.SCHEMA_CACHE_TTL_SECONDS,
                )
        except Exception as exc:
            logger.warning("Schema fetch failed for conn %s: %s", resolved_conn_id, exc)

        # ── Step 3b: Schema meta-query short-circuit ─────────────────────────
        if _is_schema_meta_query(query):
            if schema:
                summary = _summarize_schema_for_human(schema)
            else:
                import asyncio as _asyncio
                try:
                    from app.services.connection_sync import crawl_and_cache_schema
                    _asyncio.create_task(crawl_and_cache_schema(
                        connection_id=resolved_conn_id,
                        org_id=org_id,
                        db_type=db_type,
                        platform_pool=self._platform_pool,
                        platform_8400_url=settings.PLATFORM_8400_INTERNAL_URL,
                        internal_secret=settings.INTERNAL_BRIDGE_SECRET or "",
                        sage_url="",
                    ))
                except Exception as _crawl_exc:
                    logger.info("Background crawl trigger failed: %s", _crawl_exc)
                summary = (
                    "Your database is being indexed — this usually takes a few seconds. "
                    "Please try again in a moment."
                )
            return UniversalQueryResult(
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

        # ── Step 3c: Anomaly / open-ended insight detection ────────────────────
        if _is_anomaly_query(query):
            anomaly_answer = await _run_anomaly_sweep(conn_row, org_id, self._mgr)
            if session_id:
                await _set_session_context(session_id, anomaly_answer)
            return UniversalQueryResult(
                success=True,
                answer=anomaly_answer,
                data=None,
                sql_query=None,
                explanation="anomaly_sweep",
                confidence=1.0,
                execution_ms=int((time.monotonic() - t_start) * 1000),
                row_count=0,
                query_id=None,
                error=None,
            )

        # ── MongoDB: NL-to-MQL branch (bypasses SQL sanitizer) ──────────────
        if db_type == "mongodb":
            return await self._run_mongodb(
                query=query,
                conn_row=conn_row,
                org_id=org_id,
                schema=schema,
                intent=intent,
                t_start=t_start,
                user_id=user_id,
                max_rows=max_rows,
                narrate=narrate,
                org_name=org_name,
                resolved_conn_id=resolved_conn_id,
            )

        # ── Step 4: Build system prompt ──────────────────────────────────────
        if schema:
            max_tables = getattr(settings, "INTENT_SCHEMA_MAX_TABLES", 12)
            # Pass the user's query so filter_tables_by_intent can do semantic matching
            ddl = _compact_ddl_filtered(schema, intent, max_tables, query=query)
        else:
            # Schema not yet available — trigger background crawl and refuse gracefully
            import asyncio as _asyncio
            try:
                from app.services.connection_sync import crawl_and_cache_schema
                _asyncio.create_task(crawl_and_cache_schema(
                    connection_id=resolved_conn_id,
                    org_id=org_id,
                    db_type=db_type,
                    platform_pool=self._platform_pool,
                    platform_8400_url=settings.PLATFORM_8400_INTERNAL_URL,
                    internal_secret=settings.INTERNAL_BRIDGE_SECRET or "",
                    sage_url="",
                ))
            except Exception as _crawl_exc:
                logger.info("Background crawl trigger failed: %s", _crawl_exc)

            return UniversalQueryResult(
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

        # Pass db_type so the prompt uses the correct date/time syntax
        system_prompt = _build_system_prompt(ddl, db_type=db_type)

        # ── Step 5: Check cache for identical query ────────────────────────────
        cached = await _check_cache(query, org_id, resolved_conn_id)
        if cached is not None:
            cached["source"] = f"cache:{cached.get('source', 'groq_v2')}"
            cached["execution_ms"] = int((time.monotonic() - t_start) * 1000)
            # Save session context for follow-up questions
            if cached.get("answer") and session_id:
                await _set_session_context(session_id, cached["answer"])
            return UniversalQueryResult(
                success=cached.get("success", True),
                answer=cached.get("answer"),
                data=cached.get("data"),
                sql_query=cached.get("sql_query"),
                explanation=cached.get("explanation"),
                confidence=cached.get("confidence", 0.7),
                execution_ms=cached["execution_ms"],
                row_count=cached.get("row_count", 0),
                query_id=cached.get("query_id"),
                error=cached.get("error"),
                source=cached.get("source"),
            )

        # ── Step 6: LLM → sanitize → execute (with retry) ────────────────────
        from app.services.groq_client import groq_client
        from app.services.universal_sql_sanitizer import sanitize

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
                logger.error("Universal LLM error (attempt %d): %s", attempt + 1, exc)
                break

            sql_query, explanation, confidence = _parse_llm_response(raw_response)

            if not sql_query:
                error = "LLM did not return a parseable SQL query"
                last_error_feedback = "The response was not valid JSON with a 'sql' field."
                continue

            # NEW: Refuse low-confidence queries to prevent hallucinations
            LOW_CONFIDENCE_THRESHOLD = 0.4
            if confidence < LOW_CONFIDENCE_THRESHOLD:
                error = f"Low confidence ({confidence:.0%}) — query interpretation unclear"
                return UniversalQueryResult(
                    success=False,
                    answer=(
                        f"I couldn't confidently interpret your question (confidence: {confidence:.0%}). "
                        f"Could you rephrase or provide more context?\n\n"
                        f"My understanding: {explanation}"
                    ),
                    data=None,
                    sql_query=sql_query,  # Include for debugging
                    explanation=explanation,
                    confidence=confidence,
                    execution_ms=int((time.monotonic() - t_start) * 1000),
                    row_count=0,
                    query_id=None,
                    error=error,
                    was_blocked=True,
                    intent=intent,
                )

            # NEW: Validate SQL against schema (check for assumption columns)
            is_valid, schema_warning = _validate_sql_against_schema(sql_query, schema)
            if not is_valid and schema_warning:
                # Append warning to explanation so user knows assumption was made
                explanation = f"{explanation}\n\n{schema_warning}"
                logger.warning("Schema validation warning for org %s: %s", org_id, schema_warning)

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
                data, exec_error = await _execute_sql(sql_query, conn_row, org_id, self._mgr)
                if exec_error:
                    last_error_feedback = exec_error
                    error = exec_error
                    continue
                error = None
                break
            except Exception as exc:
                last_error_feedback = str(exc)
                error = str(exc)
                logger.warning(
                    "SQL execution error (attempt %d/%d): %s", attempt + 1, MAX_RETRIES, exc
                )

        t_exec_ms = int((time.monotonic() - t_start) * 1000)

        # ── Step 7: Optional narrative ─────────────────────────────────────────
        answer: Optional[str] = None
        if data is not None and narrate:
            answer = await _narrate(query, data, org_name)

        # ── Step 8: Metrics ────────────────────────────────────────────────────
        try:
            from app.core.prometheus_metrics import agency_metrics
            agency_metrics.record_chat_query(
                org_id=org_id,
                connection_id=resolved_conn_id,
                success=data is not None,
                latency_seconds=t_exec_ms / 1000,
            )
        except Exception:
            pass

        # ── Step 9: Audit log ──────────────────────────────────────────────────
        query_id: Optional[str] = None
        try:
            from app.repositories.org_connection_repo import QueryAuditRepository
            audit = QueryAuditRepository(self._platform_pool)
            query_id = await audit.log(
                org_id=org_id,
                conn_id=resolved_conn_id,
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

        # ── Step 10: Cache successful result ────────────────────────────────────
        if data is not None and not error:
            await _set_cache(
                query, org_id, resolved_conn_id,
                {
                    "success": True,
                    "answer": answer,
                    "data": data,
                    "sql_query": sql_query,
                    "explanation": explanation,
                    "confidence": confidence,
                    "row_count": len(data),
                    "query_id": query_id,
                    "error": None,
                    "source": "groq_v2",
                },
                ttl_seconds=1800,
            )

        # ── Step 11: Store session context for follow-up questions ──────────────
        if answer and session_id:
            await _set_session_context(session_id, answer)

        return UniversalQueryResult(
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
            was_blocked=was_blocked,
            block_reason=block_reason,
        )


    async def resolve_schema(
        self,
        org_id: str,
        connection_id: Optional[str] = None,
    ) -> SchemaResolutionResult:
        """Structured schema introspection — the same connection-resolution and cache-first
        schema fetch `run()` does internally (steps "Resolve connection_id if not provided"
        through "Schema (cache-first)"), factored out for callers that want the schema dict
        itself rather than a natural-language query answered against it. Deliberately does not
        alter `run()`'s own inline copy of this logic — additive only, so the existing query
        path's behavior is unchanged.
        """
        if not self._platform_pool or not self._mgr:
            return SchemaResolutionResult(
                success=False, connection_id=None, db_type=None, schema=None,
                error="Platform infrastructure not available",
            )

        resolved_conn_id = connection_id
        if not resolved_conn_id:
            try:
                from app.repositories.synced_connection_repo import SyncedConnectionRepository
                sync_repo = SyncedConnectionRepository(self._platform_pool)
                primary = await sync_repo.get_primary(org_id)
                if primary:
                    resolved_conn_id = primary["connection_id"]
            except Exception as exc:
                logger.warning("Primary connection lookup failed for org %s: %s", org_id, exc)

        if not resolved_conn_id:
            try:
                from app.repositories.org_connection_repo import OrgConnectionRepository
                direct_repo = OrgConnectionRepository(self._platform_pool)
                direct_rows = await direct_repo.list_by_org(org_id)
                primary_row = next(
                    (r for r in direct_rows if r.get("is_primary") and r.get("status") == "active"),
                    None,
                ) or next(
                    (r for r in direct_rows if r.get("status") == "active"),
                    None,
                )
                if primary_row:
                    resolved_conn_id = primary_row["id"]
            except Exception as exc:
                logger.warning("Direct connection fallback failed for org %s: %s", org_id, exc)

        if not resolved_conn_id:
            return SchemaResolutionResult(
                success=False, connection_id=None, db_type=None, schema=None,
                error="No primary database is configured for your organisation. Register a database connection first.",
            )

        from app.repositories.org_connection_repo import OrgConnectionRepository
        repo = OrgConnectionRepository(self._platform_pool)
        conn_row = await repo.get_by_id(resolved_conn_id, org_id)
        if not conn_row:
            return SchemaResolutionResult(
                success=False, connection_id=resolved_conn_id, db_type=None, schema=None,
                error=f"Connection {resolved_conn_id!r} not found or access denied",
            )

        db_type = conn_row.get("db_type", "mysql")

        try:
            from app.services.schema_discovery import get_cached_schema, refresh_schema_cache
            schema = await get_cached_schema(resolved_conn_id, self._platform_pool)
            if not schema:
                schema = await refresh_schema_cache(
                    conn_row, org_id, self._mgr, self._platform_pool,
                    ttl_seconds=settings.SCHEMA_CACHE_TTL_SECONDS,
                )
        except Exception as exc:
            logger.warning("Schema fetch failed for conn %s: %s", resolved_conn_id, exc)
            return SchemaResolutionResult(
                success=False, connection_id=resolved_conn_id, db_type=db_type, schema=None,
                error=f"Schema discovery failed: {exc}",
            )

        return SchemaResolutionResult(
            success=True, connection_id=resolved_conn_id, db_type=db_type, schema=schema,
        )

    # ── MongoDB NL-to-MQL pipeline ────────────────────────────────────────────

    async def _run_mongodb(
        self,
        *,
        query: str,
        conn_row: Dict[str, Any],
        org_id: str,
        schema: Optional[Dict[str, Any]],
        intent: str,
        t_start: float,
        user_id: str,
        max_rows: int,
        narrate: bool,
        org_name: str,
        resolved_conn_id: str,
    ) -> UniversalQueryResult:
        """MongoDB NL-to-MQL pipeline (runs instead of the SQL path for mongodb connections)."""
        from app.services.groq_client import groq_client

        # Guard: schema must be available to form a useful prompt
        if not schema:
            return UniversalQueryResult(
                success=False,
                answer=(
                    "Your MongoDB schema is still being indexed — this usually takes "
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

        # Cache check
        cached = await _check_cache(query, org_id, resolved_conn_id)
        if cached is not None:
            cached["source"] = f"cache:{cached.get('source', 'groq_mongodb')}"
            cached["execution_ms"] = int((time.monotonic() - t_start) * 1000)
            return UniversalQueryResult(
                success=cached.get("success", True),
                answer=cached.get("answer"),
                data=cached.get("data"),
                sql_query=cached.get("sql_query"),
                explanation=cached.get("explanation"),
                confidence=cached.get("confidence", 0.7),
                execution_ms=cached["execution_ms"],
                row_count=cached.get("row_count", 0),
                query_id=cached.get("query_id"),
                error=cached.get("error"),
                source=cached.get("source"),
                intent=intent,
            )

        max_tables = getattr(settings, "INTENT_SCHEMA_MAX_TABLES", 12)
        # Pass query so semantically relevant collections surface even if small
        collection_schema_text = _compact_mongo_schema(schema, max_tables, query=query)
        system_prompt = _build_mongo_system_prompt(collection_schema_text)

        pipeline: Optional[List[Any]] = None
        collection_name: Optional[str] = None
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
                    f"Previous MongoDB pipeline attempt failed with: {last_error_feedback}\n\n"
                    "Please generate a corrected aggregation pipeline."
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
                logger.error("MongoDB LLM error (attempt %d): %s", attempt + 1, exc)
                break

            pipeline, collection_name, explanation, confidence = _parse_mongo_response(
                raw_response
            )

            if not pipeline or not collection_name:
                error = "LLM did not return a parseable MongoDB pipeline"
                last_error_feedback = (
                    "The response was not valid JSON with 'pipeline' and 'collection' fields."
                )
                continue

            # Read-only enforcement (allowlist + blocked-operator scan)
            validation_err = _validate_mongo_pipeline(pipeline)
            if validation_err:
                error = f"Pipeline rejected by safety gate: {validation_err}"
                was_blocked = True
                block_reason = validation_err
                last_error_feedback = validation_err
                pipeline = None
                continue

            was_blocked = False
            block_reason = None

            # Execute
            data, exec_error = await _execute_mql(
                pipeline, collection_name, conn_row, org_id, self._mgr, max_rows
            )
            if exec_error:
                last_error_feedback = exec_error
                error = exec_error
                continue
            error = None
            break

        t_exec_ms = int((time.monotonic() - t_start) * 1000)

        # Narrative
        answer: Optional[str] = None
        if data is not None and narrate:
            answer = await _narrate(query, data, org_name)

        # Metrics
        try:
            from app.core.prometheus_metrics import agency_metrics
            agency_metrics.record_chat_query(
                org_id=org_id,
                connection_id=resolved_conn_id,
                success=data is not None,
                latency_seconds=t_exec_ms / 1000,
            )
        except Exception:
            pass

        # Audit log — store the MQL pipeline JSON in place of sql_query
        query_id: Optional[str] = None
        pipeline_json: Optional[str] = (
            json.dumps(pipeline, default=str) if pipeline else None
        )
        try:
            from app.repositories.org_connection_repo import QueryAuditRepository
            audit = QueryAuditRepository(self._platform_pool)
            query_id = await audit.log(
                org_id=org_id,
                conn_id=resolved_conn_id,
                user_id=user_id,
                nl_query=query,
                generated_sql=pipeline_json,
                row_count_returned=len(data) if data else 0,
                execution_ms=t_exec_ms,
                was_blocked=was_blocked,
                block_reason=block_reason,
                client_ip=None,
            )
        except Exception as exc:
            logger.warning("MongoDB audit log failed: %s", exc)

        # Cache successful result
        if data is not None and not error:
            await _set_cache(
                query, org_id, resolved_conn_id,
                {
                    "success": True,
                    "answer": answer,
                    "data": data,
                    "sql_query": pipeline_json,
                    "explanation": explanation,
                    "confidence": confidence,
                    "row_count": len(data),
                    "query_id": query_id,
                    "error": None,
                    "source": "groq_mongodb",
                },
                ttl_seconds=1800,
            )

        return UniversalQueryResult(
            success=data is not None,
            answer=answer,
            data=data,
            sql_query=pipeline_json,
            explanation=explanation,
            confidence=confidence,
            execution_ms=t_exec_ms,
            row_count=len(data) if data else 0,
            query_id=query_id,
            error=error,
            intent=intent,
            source="groq_mongodb",
            was_blocked=was_blocked,
            block_reason=block_reason,
        )


# ── Module-level singleton ────────────────────────────────────────────────────

_universal_engine: Optional[UniversalNL2SQLEngine] = None


def init_universal_engine(
    platform_pool,
    connection_manager,
    crypto,
) -> UniversalNL2SQLEngine:
    """Initialise the global UniversalNL2SQLEngine. Call once in lifespan."""
    global _universal_engine
    _universal_engine = UniversalNL2SQLEngine(
        platform_pool=platform_pool,
        connection_manager=connection_manager,
        crypto=crypto,
    )
    return _universal_engine


def get_universal_engine() -> Optional[UniversalNL2SQLEngine]:
    """Return the singleton."""
    return _universal_engine
