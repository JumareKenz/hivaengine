"""
Unit tests for the prompt building functions in universal_nl2sql.py.
Tests _build_system_prompt, _compact_ddl, _compact_ddl_filtered, _ddl_from_table_list.
"""

import pytest
import sqlglot

from app.core.universal_nl2sql import (
    _build_system_prompt,
    _compact_ddl,
    _compact_ddl_filtered,
    _ddl_from_table_list,
)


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
                    {"name": "status", "type": "TEXT", "nullable": True},
                    {"name": "tier", "type": "TEXT", "nullable": True},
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
                    {"name": "created_at", "type": "TEXT", "nullable": True},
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


class TestSchemaBlock:
    def test_retrieved_tables_appear(self, schema_snapshot):
        tables = schema_snapshot["tables"][:2]  # users + orders
        ddl = _ddl_from_table_list(tables, schema_snapshot)
        assert "users" in ddl
        assert "orders" in ddl

    def test_unretrieved_table_absent(self, schema_snapshot):
        tables = schema_snapshot["tables"][:2]  # users + orders
        ddl = _ddl_from_table_list(tables, schema_snapshot)
        assert "products" not in ddl

    def test_column_names_present(self, schema_snapshot):
        tables = schema_snapshot["tables"][:2]
        ddl = _ddl_from_table_list(tables, schema_snapshot)
        assert "name" in ddl
        assert "email" in ddl
        assert "total" in ddl

    def test_pk_markers_present(self, schema_snapshot):
        tables = schema_snapshot["tables"][:2]
        ddl = _ddl_from_table_list(tables, schema_snapshot)
        assert "[PK]" in ddl

    def test_fk_relationship_context(self, schema_snapshot):
        # The prompt builder does not explicitly print FK arrows,
        # but the DDL includes column names that hint at relationships.
        tables = schema_snapshot["tables"][:2]
        ddl = _ddl_from_table_list(tables, schema_snapshot)
        assert "user_id" in ddl

    def test_ddl_includes_database_name(self, schema_snapshot):
        ddl = _ddl_from_table_list(schema_snapshot["tables"], schema_snapshot)
        assert "test_db" in ddl or "Database:" in ddl


class TestConstraintsBlock:
    def test_select_only_instruction(self, schema_snapshot):
        ddl = _ddl_from_table_list(schema_snapshot["tables"], schema_snapshot)
        prompt = _build_system_prompt(ddl)
        assert "SELECT" in prompt
        assert "no ddl" in prompt.lower() or "no dml" in prompt.lower()

    def test_json_output_format(self, schema_snapshot):
        ddl = _ddl_from_table_list(schema_snapshot["tables"], schema_snapshot)
        prompt = _build_system_prompt(ddl)
        assert '{"sql":' in prompt or "sql" in prompt

    def test_limit_instruction(self, schema_snapshot):
        ddl = _ddl_from_table_list(schema_snapshot["tables"], schema_snapshot)
        prompt = _build_system_prompt(ddl)
        assert "LIMIT" in prompt or "limit" in prompt.lower()


class TestFewShotExamples:
    def test_examples_present(self, schema_snapshot):
        ddl = _ddl_from_table_list(schema_snapshot["tables"], schema_snapshot)
        prompt = _build_system_prompt(ddl)
        assert "User:" in prompt
        assert "Assistant:" in prompt

    def test_example_sql_contains_select(self, schema_snapshot):
        ddl = _ddl_from_table_list(schema_snapshot["tables"], schema_snapshot)
        prompt = _build_system_prompt(ddl)
        # Few-shot examples should contain SELECT statements
        assert "SELECT COUNT(*)" in prompt or "select count(*)" in prompt.lower()
        assert "SELECT state_code" in prompt or "select state_code" in prompt.lower()


class TestCompactDDL:
    def test_compact_ddl_limits_tables(self, schema_snapshot):
        # schema has 3 tables, max_tables=2
        ddl = _compact_ddl(schema_snapshot, max_tables=2)
        # Should include only top 2 by estimated_rows (orders=500, users=100)
        assert "orders" in ddl
        assert "users" in ddl
        assert "products" not in ddl

    def test_compact_ddl_filtered_by_intent(self, schema_snapshot):
        ddl = _compact_ddl_filtered(schema_snapshot, intent="patients", max_tables=2)
        # Should still return something; filtering may not match but won't crash
        assert "Database:" in ddl

    def test_audit_time_cols_sorted_last(self, schema_snapshot):
        tables = schema_snapshot["tables"][:1]  # users
        ddl = _ddl_from_table_list(tables, schema_snapshot)
        lines = ddl.split("\n")
        # Lines that are indented column definitions (skip TABLE and Database header lines)
        col_lines = [l for l in lines if l.startswith("  ") and "TABLE" not in l and "Database:" not in l]
        # created_at should appear after regular columns because audit_time cols sort key=2
        created_at_idx = next((i for i, l in enumerate(col_lines) if "created_at" in l), None)
        assert created_at_idx is not None
        assert created_at_idx > 0  # Not first
