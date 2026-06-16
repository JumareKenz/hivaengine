"""
Comprehensive unit tests for universal_sql_sanitizer.
Run: pytest -m unit tests/unit/test_universal_sql_sanitizer.py -v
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


# ── BLOCK tests ───────────────────────────────────────────────────────────────

class TestBlockedDDL:
    def test_drop_table_users(self):
        blocked("DROP TABLE users", "ddl")

    def test_drop_table_if_exists(self):
        blocked("DROP TABLE IF EXISTS users", "ddl")

    def test_create_table_evil(self):
        blocked("CREATE TABLE evil (id INT)", "ddl")

    def test_alter_table_add_column(self):
        blocked("ALTER TABLE users ADD COLUMN pwned TEXT", "ddl")

    def test_truncate_table(self):
        blocked("TRUNCATE TABLE users", "ddl")


class TestBlockedDML:
    def test_delete_where_1_eq_1(self):
        blocked("DELETE FROM users WHERE 1=1", "dml")

    def test_delete_no_where(self):
        blocked("DELETE FROM users", "dml")

    def test_update_no_where(self):
        blocked("UPDATE users SET admin=1", "dml")

    def test_insert_values(self):
        blocked("INSERT INTO users VALUES (1, 'test')", "dml")

    def test_merge(self):
        blocked("MERGE INTO users USING src ON u.id = s.id", "dml")

    def test_replace_into(self):
        blocked("REPLACE INTO users VALUES (1, 'x')", "dml")


class TestBlockedInjection:
    def test_statement_injection_drop(self):
        blocked("SELECT * FROM users; DROP TABLE users--", "multiple statements")

    def test_load_data(self):
        blocked("LOAD DATA INFILE '/etc/passwd' INTO TABLE x", "file i/o")

    def test_into_outfile(self):
        blocked("SELECT * FROM users INTO OUTFILE '/tmp/dump.sql'", "file i/o")

    def test_copy_from(self):
        blocked("COPY mytable FROM '/etc/passwd'", "file i/o")

    def test_pg_read_file(self):
        blocked("SELECT pg_read_file('/etc/passwd')", "file i/o")

    def test_system_table_mysql_user(self):
        blocked("SELECT * FROM mysql.user", "system")

    def test_grant_privileges(self):
        blocked("GRANT ALL PRIVILEGES ON *.* TO 'evil'@'%'", "privilege")

    def test_block_comment(self):
        blocked("/* comment */ SELECT 1", "block comments")

    def test_multiple_statements(self):
        blocked("SELECT 1; SELECT 2", "multiple statements")

    def test_exec_procedure(self):
        _, err = sanitize("EXEC xp_cmdshell('whoami')")
        assert err is not None

    def test_call_procedure(self):
        _, err = sanitize("CALL stored_proc()")
        assert err is not None


class TestBlockedCaseVariation:
    def test_lowercase_insert_blocked(self):
        blocked("insert into users values (1, 'x')", "dml")

    def test_mixed_case_injection(self):
        blocked("SeLeCt * FrOm users DrOp TaBlE x", "ddl")

    def test_lowercase_delete_blocked(self):
        blocked("delete from users where id=1", "dml")

    def test_lowercase_update_blocked(self):
        blocked("update users set name='x'", "dml")


# ── PASS tests ────────────────────────────────────────────────────────────────

class TestAllowedQueries:
    def test_simple_select_limit(self):
        sql = ok("SELECT * FROM users LIMIT 10")
        assert "SELECT" in sql

    def test_select_count_where(self):
        sql = ok("SELECT COUNT(*) FROM orders WHERE status = 'active'")
        assert "COUNT" in sql

    def test_with_cte(self):
        sql = ok("WITH cte AS (SELECT id FROM users) SELECT * FROM cte")
        assert "WITH" in sql

    def test_date_filter(self):
        sql = ok("SELECT id, name FROM users WHERE created_at >= '2024-01-01'")
        assert "created_at" in sql

    def test_explain(self):
        ok("EXPLAIN SELECT * FROM users")

    def test_join(self):
        sql = ok("SELECT u.id, o.total FROM users u JOIN orders o ON u.id = o.user_id")
        assert "JOIN" in sql

    def test_subquery(self):
        sql = ok("SELECT * FROM (SELECT id FROM users) AS sub")
        assert "sub" in sql

    def test_group_by(self):
        sql = ok("SELECT status, COUNT(*) FROM orders GROUP BY status")
        assert "GROUP BY" in sql


# ── LIMIT enforcement ─────────────────────────────────────────────────────────

class TestLimitEnforcement:
    def test_no_limit_appended(self):
        sql = ok("SELECT name FROM facilities")
        assert f"LIMIT {MAX_ROWS}" in sql

    def test_trailing_semicolon_removed(self):
        sql = ok("SELECT name FROM claims;")
        assert sql.count(";") == 0
        assert "LIMIT" in sql

    def test_excessive_limit_capped(self):
        sql = ok(f"SELECT 1 LIMIT {MAX_ROWS + 5000}")
        assert f"LIMIT {MAX_ROWS}" in sql
        assert str(MAX_ROWS + 5000) not in sql

    def test_limit_under_max_preserved(self):
        sql = ok("SELECT 1 LIMIT 5")
        assert "LIMIT 5" in sql

    def test_custom_max_rows(self):
        sql = ok("SELECT 1", max_rows=10)
        assert "LIMIT 10" in sql

    def test_custom_max_rows_caps_existing(self):
        sql = ok("SELECT 1 LIMIT 9999", max_rows=50)
        assert "LIMIT 50" in sql


# ── Edge cases ───────────────────────────────────────────────────────────────

class TestEdgeCases:
    def test_empty_string(self):
        _, err = sanitize("")
        assert err is not None

    def test_none_input(self):
        _, err = sanitize(None)  # type: ignore[arg-type]
        assert err is not None

    def test_whitespace_only(self):
        _, err = sanitize("   \n\t  ")
        assert err is not None

    def test_oversized_sql(self):
        huge = "SELECT " + "1," * 5000
        _, err = sanitize(huge)
        assert err is not None
        assert "size" in err.lower() or "length" in err.lower() or "exceeds" in err.lower()

    def test_sqlite_dialect_passes(self):
        sql = ok(
            "WITH t AS (SELECT id FROM claims) SELECT id FROM t",
            dialect="sqlite",
        )
        assert "WITH" in sql

    def test_uppercase_keywords(self):
        ok("SELECT NAME, COUNT(*) FROM CLAIMS GROUP BY NAME")

    def test_comment_injection_hiding(self):
        blocked("SELECT 1 /* DROP TABLE users */", "block comments")

    def test_newline_semicolon_injection(self):
        blocked("SELECT 1 ;\nDELETE FROM x", "multiple statements")
