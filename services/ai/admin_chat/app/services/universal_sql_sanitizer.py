"""
Universal SQL sanitizer – dialect-neutral pre-execution safety gate.

Three layers of read-only enforcement
──────────────────────────────────────
  Layer 1 (DB-level)      Customer provisions a read-only DB user.
  Layer 2 (Session-level) Pool init_command / server_settings enforce
                          read-only transactions.
  Layer 3 (This module)   Pre-execution regex check blocks any SQL that
                          is not a plain SELECT/WITH/EXPLAIN.

Additional protections
──────────────────────
  • Block comments (/* … */) blocked first – common injection-hiding vector
  • Multiple statements (;) blocked second
  • File I/O: LOAD DATA, INTO OUTFILE, COPY FROM, pg_read_file
  • System credential tables: mysql.user, pg_shadow, pg_hba_file, …
  • Privilege ops: GRANT, REVOKE, SET ROLE, SET SESSION AUTHORIZATION
  • DML blocked: INSERT, UPDATE, DELETE, MERGE, REPLACE, UPSERT
  • DDL blocked: CREATE, DROP, ALTER, TRUNCATE, RENAME
  • SQL must start with SELECT, WITH, or EXPLAIN (catch-all for unlisted ops)
  • Row limit enforced: LIMIT appended / capped at MAX_ROWS (default 1000)
  • Maximum SQL byte length enforced (8 KiB)

Check order: blocked patterns are tested FIRST (so specific error messages
are returned for each violation category).  The SELECT-start guard acts as
the final catch-all for anything not matched by name above.

Usage
─────
    clean_sql, err = sanitize(raw_sql, dialect="mysql")
    if err:
        raise HTTPException(400, detail=err)
    # execute clean_sql safely

Returns
───────
    (clean_sql, None)   – safe SQL with LIMIT enforced
    (None, error_msg)   – rejected; do NOT execute
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

# ── Tuneable constants ────────────────────────────────────────────────────────

MAX_ROWS: int = 1_000
MAX_SQL_BYTES: int = 8_192  # 8 KiB

_FLAGS = re.IGNORECASE | re.DOTALL

# ── Pre-compiled blocked patterns ─────────────────────────────────────────────
#
# ORDER MATTERS – checks run top-to-bottom; first match wins.
# Most-specific / injection-hiding patterns come first so their error
# messages surface rather than being pre-empted by a later general rule.

_BLOCKED_PATTERNS: list[tuple[re.Pattern, str]] = [

    # 1. Block comments – must be first because they can hide other keywords
    #    inside them (e.g. SELECT 1 /* DROP TABLE x */)
    (
        re.compile(r"/\*.*?\*/", _FLAGS),
        "Inline block comments (/* … */) are forbidden",
    ),

    # 2. Multiple statements – catches ; followed by any non-whitespace
    (
        re.compile(r";\s*\S", _FLAGS),
        "Multiple statements separated by ';' are forbidden",
    ),

    # 3. File I/O
    (
        re.compile(
            r"\b(LOAD\s+DATA|INTO\s+OUTFILE|INTO\s+DUMPFILE|"
            r"COPY\s+\S+\s+FROM|pg_read_file|pg_ls_dir)\b",
            _FLAGS,
        ),
        "File I/O operations are forbidden",
    ),

    # 4. System / credential tables that expose DB user passwords
    (
        re.compile(
            r"(mysql\.user|mysql\.db|pg_shadow|pg_authid|pg_hba_file|"
            r"pg_ident_file_mappings|information_schema\.user_priv|"
            r"sys\.user_summary)",
            _FLAGS,
        ),
        "Access to system credential tables is forbidden",
    ),

    # 5. Privilege escalation
    (
        re.compile(
            r"\b(GRANT|REVOKE|SET\s+ROLE|SET\s+SESSION\s+AUTHORIZATION)\b",
            _FLAGS,
        ),
        "Privilege-change statements (GRANT/REVOKE/SET ROLE) are forbidden",
    ),

    # 6. DML (checked before DDL so UPDATE/DELETE give the DML message)
    (
        re.compile(
            r"\b(INSERT|UPDATE|DELETE|MERGE|REPLACE|UPSERT|CALL|EXECUTE|EXEC)\b",
            _FLAGS,
        ),
        "DML / stored-procedure calls (INSERT/UPDATE/DELETE/MERGE/…) are forbidden",
    ),

    # 7. DDL
    (
        re.compile(
            r"\b(DROP|CREATE|ALTER|TRUNCATE|RENAME)\b",
            _FLAGS,
        ),
        "DDL statements (DROP/CREATE/ALTER/TRUNCATE/RENAME) are forbidden",
    ),
]

_LIMIT_RE = re.compile(r"\bLIMIT\s+(\d+)\b", re.IGNORECASE)
_SELECT_START_RE = re.compile(
    r"^\s*(SELECT|WITH\b|EXPLAIN\b)", re.IGNORECASE | re.MULTILINE
)


# ── Public API ────────────────────────────────────────────────────────────────

def sanitize(
    sql: str,
    dialect: str = "mysql",
    max_rows: int = MAX_ROWS,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Sanitise *sql* and enforce a row limit.

    Parameters
    ──────────
    sql      Raw SQL string produced by the LLM.
    dialect  ``"mysql"`` or ``"postgresql"`` – reserved for future dialect-
             specific extensions; core logic is dialect-neutral today.
    max_rows Hard cap on returned rows (default: MAX_ROWS = 1 000).

    Returns
    ───────
    ``(clean_sql, None)`` if safe, or ``(None, error_message)`` if rejected.
    """
    if not sql or not isinstance(sql, str):
        return None, "SQL is empty or not a string"

    # ── Byte length guard ─────────────────────────────────────────────────
    if len(sql.encode("utf-8")) > MAX_SQL_BYTES:
        return None, (
            f"SQL exceeds maximum allowed size "
            f"({MAX_SQL_BYTES} bytes); simplify your query"
        )

    stripped = sql.strip()

    # ── Check blocked patterns FIRST (specific error messages) ───────────
    #
    # This ordering is intentional: a statement like  DROP TABLE x  will
    # be caught here (DDL message) rather than by the SELECT-start guard
    # below (which would produce a generic "Only SELECT" message).
    for pattern, reason in _BLOCKED_PATTERNS:
        if pattern.search(stripped):
            return None, reason

    # ── Catch-all: SQL must start with SELECT, WITH, or EXPLAIN ──────────
    #
    # After all named blocked patterns are checked, anything that still
    # doesn't start with SELECT/WITH/EXPLAIN is rejected with a generic
    # message (covers EXEC, CALL, SET, etc. not listed above).
    if not _SELECT_START_RE.match(stripped):
        first_token = stripped.split()[0].upper() if stripped.split() else "(empty)"
        return None, (
            f"Only SELECT / WITH / EXPLAIN queries are permitted; "
            f"got '{first_token}'"
        )

    # ── Enforce LIMIT ─────────────────────────────────────────────────────
    stripped = _enforce_limit(stripped, max_rows)

    return stripped, None


def _enforce_limit(sql: str, max_rows: int) -> str:
    """
    Ensure the query has ``LIMIT ≤ max_rows``.

    • If no LIMIT clause: append ``LIMIT {max_rows}``
    • If LIMIT exists but > max_rows: replace with max_rows
    • If LIMIT exists and ≤ max_rows: leave unchanged
    """
    match = _LIMIT_RE.search(sql)
    if match:
        existing = int(match.group(1))
        if existing > max_rows:
            sql = sql[: match.start()] + f"LIMIT {max_rows}" + sql[match.end():]
    else:
        sql = sql.rstrip().rstrip(";")
        sql += f"\nLIMIT {max_rows}"
    return sql


# ── Convenience: raise ValueError on failure ──────────────────────────────────

def sanitize_or_raise(
    sql: str,
    dialect: str = "mysql",
    max_rows: int = MAX_ROWS,
) -> str:
    """
    Like ``sanitize()`` but raises ``ValueError`` on rejection.
    Use in service-layer code that already has error handling.
    """
    clean, err = sanitize(sql, dialect=dialect, max_rows=max_rows)
    if err:
        raise ValueError(f"SQL rejected by sanitizer: {err}")
    return clean  # type: ignore[return-value]
