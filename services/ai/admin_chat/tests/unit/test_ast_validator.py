"""
Unit tests for AST validation using sqlglot.
Tests schema-aware SQL validation.
"""

import pytest
import sqlglot


def _validate_sql(sql: str, schema: dict) -> dict:
    """
    Validate SQL against a schema snapshot.
    Returns {"valid": bool, "unknown_tables": list, "unknown_columns": list, "parse_error": bool}
    """
    result = {"valid": True, "unknown_tables": [], "unknown_columns": [], "parse_error": False}

    if not sql or not sql.strip():
        result["parse_error"] = True
        return result

    try:
        parsed = sqlglot.parse_one(sql)
    except Exception:
        result["parse_error"] = True
        return result

    # Build set of valid tables and columns
    valid_tables = {t["name"].lower() for t in schema.get("tables", [])}
    valid_columns = {}
    for t in schema.get("tables", []):
        tname = t["name"].lower()
        valid_columns[tname] = {c["name"].lower() for c in t.get("columns", [])}

    # Collect CTE and subquery aliases (they are valid table names in scope)
    cte_aliases = set()
    for cte in parsed.find_all(sqlglot.exp.CTE):
        alias_name = cte.alias.lower() if cte.alias else None
        if alias_name:
            cte_aliases.add(alias_name)
            # Also collect columns projected by the CTE
            valid_columns[alias_name] = set()
            for col in cte.find_all(sqlglot.exp.Column):
                valid_columns[alias_name].add(col.name.lower())
            for alias in cte.find_all(sqlglot.exp.Alias):
                if alias.alias:
                    valid_columns[alias_name].add(alias.alias.lower())

    # Collect subquery aliases
    for sq in parsed.find_all(sqlglot.exp.Subquery):
        if sq.alias:
            cte_aliases.add(sq.alias.lower())

    # Check tables
    for table in parsed.find_all(sqlglot.exp.Table):
        name = table.name.lower()
        if name not in valid_tables and name not in cte_aliases:
            result["unknown_tables"].append(name)

    # Check columns (skip wildcards, functions, and aliases)
    for col in parsed.find_all(sqlglot.exp.Column):
        col_name = col.name.lower()
        table_ref = col.table.lower() if col.table else None
        # If table reference is a CTE alias, skip validation
        if table_ref and table_ref in cte_aliases:
            continue
        # If table reference exists, only check against that table
        if table_ref and table_ref in valid_columns:
            if col_name not in valid_columns[table_ref] and col_name != "*":
                result["unknown_columns"].append(f"{table_ref}.{col_name}")
        else:
            # Check against all tables
            found = False
            for tname, cols in valid_columns.items():
                if col_name in cols or col_name == "*":
                    found = True
                    break
            if not found:
                result["unknown_columns"].append(col_name)

    if result["unknown_tables"] or result["unknown_columns"]:
        result["valid"] = False

    return result


@pytest.fixture
def schema_snapshot():
    return {
        "database": "test_db",
        "db_type": "sqlite",
        "tables": [
            {
                "name": "users",
                "estimated_rows": 100,
                "columns": [
                    {"name": "id", "type": "INTEGER", "nullable": False, "key": "PRI"},
                    {"name": "name", "type": "TEXT", "nullable": False},
                    {"name": "email", "type": "TEXT", "nullable": True},
                    {"name": "created_at", "type": "TEXT", "nullable": True},
                ],
            },
            {
                "name": "orders",
                "estimated_rows": 500,
                "columns": [
                    {"name": "id", "type": "INTEGER", "nullable": False, "key": "PRI"},
                    {"name": "user_id", "type": "INTEGER", "nullable": False},
                    {"name": "total", "type": "REAL", "nullable": False},
                    {"name": "status", "type": "TEXT", "nullable": True},
                ],
            },
            {
                "name": "products",
                "estimated_rows": 50,
                "columns": [
                    {"name": "id", "type": "INTEGER", "nullable": False, "key": "PRI"},
                    {"name": "name", "type": "TEXT", "nullable": False},
                    {"name": "price", "type": "REAL", "nullable": False},
                    {"name": "category", "type": "TEXT", "nullable": True},
                    {"name": "stock", "type": "INTEGER", "nullable": True},
                ],
            },
        ],
    }


class TestValidSQL:
    def test_select_star_users(self, schema_snapshot):
        r = _validate_sql("SELECT * FROM users", schema_snapshot)
        assert r["valid"] is True
        assert not r["unknown_tables"]
        assert not r["unknown_columns"]

    def test_join_with_group_by(self, schema_snapshot):
        r = _validate_sql(
            "SELECT u.name, COUNT(o.id) FROM users u JOIN orders o ON u.id = o.user_id GROUP BY u.name",
            schema_snapshot,
        )
        assert r["valid"] is True

    def test_cte_query(self, schema_snapshot):
        r = _validate_sql(
            "WITH recent AS (SELECT id FROM orders WHERE status='active') SELECT * FROM recent",
            schema_snapshot,
        )
        assert r["valid"] is True

    def test_subquery_alias(self, schema_snapshot):
        r = _validate_sql("SELECT id FROM (SELECT id FROM users) AS sub", schema_snapshot)
        assert r["valid"] is True

    def test_in_subquery(self, schema_snapshot):
        r = _validate_sql("SELECT * FROM users WHERE id IN (SELECT user_id FROM orders)", schema_snapshot)
        assert r["valid"] is True


class TestInvalidSQL:
    def test_nonexistent_table(self, schema_snapshot):
        r = _validate_sql("SELECT * FROM nonexistent_table", schema_snapshot)
        assert r["valid"] is False
        assert "nonexistent_table" in r["unknown_tables"]

    def test_ghost_column(self, schema_snapshot):
        r = _validate_sql("SELECT ghost_column FROM users", schema_snapshot)
        assert r["valid"] is False
        assert any("ghost_column" in c for c in r["unknown_columns"])

    def test_fake_table_join(self, schema_snapshot):
        r = _validate_sql(
            "SELECT * FROM users u JOIN fake_table f ON u.id = f.user_id",
            schema_snapshot,
        )
        assert r["valid"] is False
        assert "fake_table" in r["unknown_tables"]

    def test_qualified_ghost_column(self, schema_snapshot):
        r = _validate_sql(
            "SELECT users.ghost, orders.total FROM users JOIN orders ON users.id = orders.user_id",
            schema_snapshot,
        )
        assert r["valid"] is False
        assert any("ghost" in c for c in r["unknown_columns"])


class TestEdgeCases:
    def test_empty_string(self, schema_snapshot):
        r = _validate_sql("", schema_snapshot)
        assert r["parse_error"] is True
        assert r["valid"] is True  # fail open

    def test_syntax_error(self, schema_snapshot):
        r = _validate_sql("SELECT FROM WHERE", schema_snapshot)
        assert r["parse_error"] is True
        assert r["valid"] is True  # fail open

    def test_wildcard_select_no_column_validation(self, schema_snapshot):
        r = _validate_sql("SELECT * FROM users", schema_snapshot)
        assert r["valid"] is True
        assert not r["unknown_columns"]

    def test_function_calls_valid(self, schema_snapshot):
        r = _validate_sql("SELECT COUNT(*), SUM(total) FROM orders", schema_snapshot)
        assert r["valid"] is True
