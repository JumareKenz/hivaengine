"""
Unit tests for universal_sql_sanitizer.

Run:
  cd services/ai/admin_chat
  pytest tests/agency/test_universal_sanitizer.py -v
"""

import pytest

from app.services.universal_sql_sanitizer import sanitize, MAX_ROWS


# ── Helpers ───────────────────────────────────────────────────────────────────

def ok(sql: str, **kw) -> str:
    """Assert sanitize passes and return the cleaned SQL."""
    clean, err = sanitize(sql, **kw)
    assert err is None, f"Expected pass but got error: {err!r} for SQL: {sql!r}"
    assert clean is not None
    return clean


def blocked(sql: str, fragment: str = "", **kw) -> str:
    """Assert sanitize rejects and optionally check the error message."""
    clean, err = sanitize(sql, **kw)
    assert err is not None, f"Expected block but sanitizer passed: {sql!r}"
    assert clean is None
    if fragment:
        assert fragment.lower() in err.lower(), (
            f"Expected '{fragment}' in error {err!r}"
        )
    return err


# ── Valid queries ─────────────────────────────────────────────────────────────

class TestValidQueries:

    def test_simple_select(self):
        sql = ok("SELECT id, name FROM claims WHERE lga = 'Ife'")
        assert "SELECT" in sql

    def test_with_cte(self):
        sql = ok("WITH cte AS (SELECT 1 AS n) SELECT * FROM cte")
        assert "WITH" in sql

    def test_explain(self):
        ok("EXPLAIN SELECT * FROM users")

    def test_whitespace_leading(self):
        ok("  \n\t SELECT 1 ")

    def test_limit_already_present_under_max(self):
        sql = ok("SELECT id FROM claims LIMIT 50")
        assert "LIMIT 50" in sql

    def test_limit_not_capped_when_under_max(self):
        sql = ok(f"SELECT 1 LIMIT {MAX_ROWS}")
        assert f"LIMIT {MAX_ROWS}" in sql


# ── LIMIT enforcement ─────────────────────────────────────────────────────────

class TestLimitEnforcement:

    def test_no_limit_appended(self):
        sql = ok("SELECT name FROM facilities")
        assert f"LIMIT {MAX_ROWS}" in sql

    def test_excessive_limit_capped(self):
        sql = ok(f"SELECT 1 LIMIT {MAX_ROWS + 5000}")
        assert f"LIMIT {MAX_ROWS}" in sql
        assert str(MAX_ROWS + 5000) not in sql

    def test_custom_max_rows(self):
        sql = ok("SELECT 1", max_rows=10)
        assert "LIMIT 10" in sql

    def test_custom_max_rows_caps_existing(self):
        sql = ok("SELECT 1 LIMIT 9999", max_rows=50)
        assert "LIMIT 50" in sql

    def test_trailing_semicolon_removed_before_limit(self):
        sql = ok("SELECT name FROM claims;")
        assert sql.count(";") == 0
        assert "LIMIT" in sql


# ── DDL blocking ──────────────────────────────────────────────────────────────

class TestDDLBlocked:

    def test_drop_table(self):
        blocked("DROP TABLE claims", "DDL")

    def test_create_table(self):
        blocked("CREATE TABLE hacked (id INT)", "DDL")

    def test_alter_table(self):
        blocked("ALTER TABLE users ADD COLUMN admin BOOLEAN", "DDL")

    def test_truncate(self):
        blocked("TRUNCATE TABLE claims", "DDL")

    def test_rename(self):
        blocked("RENAME TABLE claims TO deleted_claims", "DDL")

    def test_mixed_case_drop(self):
        blocked("drop table claims", "DDL")


# ── DML blocking ──────────────────────────────────────────────────────────────

class TestDMLBlocked:

    def test_insert(self):
        blocked("INSERT INTO claims VALUES (1, 'test')", "DML")

    def test_update(self):
        blocked("UPDATE claims SET status = 'fraud'", "DML")

    def test_delete(self):
        blocked("DELETE FROM claims WHERE id = 1", "DML")

    def test_merge(self):
        blocked("MERGE INTO claims USING ...", "DML")

    def test_replace_into(self):
        blocked("REPLACE INTO claims VALUES (1, 'x')", "DML")


# ── Privilege escalation blocking ────────────────────────────────────────────

class TestPrivilegeBlocked:

    def test_grant(self):
        blocked("GRANT ALL ON claims TO attacker", "Privilege")

    def test_revoke(self):
        blocked("REVOKE SELECT ON claims FROM user", "Privilege")

    def test_set_role(self):
        blocked("SET ROLE admin", "Privilege")


# ── System table blocking ─────────────────────────────────────────────────────

class TestSystemTablesBlocked:

    def test_mysql_user(self):
        blocked("SELECT * FROM mysql.user", "system")

    def test_pg_shadow(self):
        blocked("SELECT * FROM pg_shadow", "system")

    def test_information_schema_user_privileges(self):
        blocked(
            "SELECT * FROM information_schema.user_priv",
            "system",
        )


# ── File I/O blocking ─────────────────────────────────────────────────────────

class TestFileIOBlocked:

    def test_load_data(self):
        blocked("LOAD DATA INFILE '/etc/passwd' INTO TABLE x", "File I/O")

    def test_into_outfile(self):
        blocked("SELECT * FROM claims INTO OUTFILE '/tmp/dump.csv'", "File I/O")

    def test_pg_read_file(self):
        blocked("SELECT pg_read_file('/etc/passwd')", "File I/O")


# ── Multiple-statement blocking ───────────────────────────────────────────────

class TestMultipleStatements:

    def test_semicolon_separator(self):
        blocked("SELECT 1; DROP TABLE claims", "Multiple statements")

    def test_semicolon_with_whitespace(self):
        blocked("SELECT 1 ;\nDELETE FROM x", "Multiple statements")


# ── Block comment blocking ────────────────────────────────────────────────────

class TestBlockComments:

    def test_basic_block_comment(self):
        blocked("SELECT /* comment */ 1", "block comments")

    def test_injection_hiding_via_comment(self):
        blocked("SELECT 1 /* DROP TABLE users */", "block comments")


# ── Non-SELECT start ──────────────────────────────────────────────────────────

class TestNonSelectStart:

    def test_exec(self):
        # EXEC is DML-classified; blocked either as DML or Only-SELECT
        _, err = sanitize("EXEC sp_help")
        assert err is not None

    def test_call(self):
        # CALL is DML-classified; blocked either as DML or Only-SELECT
        _, err = sanitize("CALL stored_proc()")
        assert err is not None

    def test_set(self):
        # SET starts a multi-statement; blocked either as "Multiple statements" or "Only SELECT"
        _, err = sanitize("SET @var = 1; SELECT @var")
        assert err is not None


# ── Edge cases ────────────────────────────────────────────────────────────────

class TestEdgeCases:

    def test_empty_string(self):
        _, err = sanitize("")
        assert err is not None

    def test_none_like_input(self):
        _, err = sanitize(None)  # type: ignore
        assert err is not None

    def test_oversized_sql(self):
        huge = "SELECT " + "1," * 5000
        _, err = sanitize(huge)
        assert err is not None
        assert "size" in err.lower() or "length" in err.lower()

    def test_postgres_dialect_passes(self):
        sql = ok(
            "WITH t AS (SELECT id FROM claims) SELECT id FROM t",
            dialect="postgresql",
        )
        assert "WITH" in sql

    def test_uppercase_keywords(self):
        ok("SELECT NAME, COUNT(*) FROM CLAIMS GROUP BY NAME")

    def test_subquery_allowed(self):
        ok("SELECT * FROM (SELECT id, name FROM claims LIMIT 5) sub")
