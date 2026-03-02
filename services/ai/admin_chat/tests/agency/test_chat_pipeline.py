"""
Unit tests for OrgSQLGenerationPipeline and the /api/v1/agency/chat/query endpoint.

Run:
  cd services/ai/admin_chat
  pytest tests/agency/test_chat_pipeline.py -v
"""

from __future__ import annotations

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_conn_row(db_type: str = "mysql") -> dict:
    return {
        "id": "conn-111",
        "org_id": "org-aaa",
        "db_type": db_type,
        "host_encrypted": "ENC_host",
        "encrypted_password": "ENC_pass",
        "encryption_key_id": "key-1",
        "status": "active",
    }


def _make_schema() -> dict:
    return {
        "db_type": "mysql",
        "database": "his",
        "total_tables": 2,
        "tables": [
            {
                "name": "claims",
                "estimated_rows": 12000,
                "columns": [
                    {"name": "id", "type": "INT", "nullable": False, "key": "PRI"},
                    {"name": "amount", "type": "DECIMAL", "nullable": True, "key": ""},
                    {"name": "status", "type": "VARCHAR", "nullable": True, "key": ""},
                    {"name": "created_at", "type": "DATETIME", "nullable": True, "key": ""},
                ],
            },
            {
                "name": "facilities",
                "estimated_rows": 350,
                "columns": [
                    {"name": "id", "type": "INT", "nullable": False, "key": "PRI"},
                    {"name": "name", "type": "VARCHAR", "nullable": True, "key": ""},
                ],
            },
        ],
    }


@pytest.fixture
def fake_repo(monkeypatch):
    """Patch OrgConnectionRepository to return a fake connection row."""
    conn_row = _make_conn_row()
    mock = MagicMock()
    mock.get_by_id = AsyncMock(return_value=conn_row)
    mock.get_primary = AsyncMock(return_value=conn_row)

    audit_mock = MagicMock()
    audit_mock.log = AsyncMock(return_value="audit-uuid-1")

    monkeypatch.setattr(
        "app.services.org_sql_pipeline.OrgConnectionRepository",
        lambda pool: mock,
    )
    monkeypatch.setattr(
        "app.services.org_sql_pipeline.QueryAuditRepository",
        lambda pool: audit_mock,
    )
    return mock, audit_mock


@pytest.fixture
def fake_schema(monkeypatch):
    """Patch schema discovery to return a pre-built schema."""
    schema = _make_schema()
    # Patch on the source module (lazy-imported inside pipeline.run())
    import app.services.schema_discovery as _sd
    monkeypatch.setattr(_sd, "get_cached_schema", AsyncMock(return_value=schema))
    monkeypatch.setattr(_sd, "refresh_schema_cache", AsyncMock(return_value=schema))


@pytest.fixture
def fake_groq_sql(monkeypatch):
    """Patch groq_client.generate to return valid SQL JSON."""
    async def _generate(prompt, system_prompt=None, temperature=0.1, max_tokens=2000):
        if "narrative" in (system_prompt or "").lower() or temperature > 0.2:
            return "Query returned 1 result with relevant data."
        return json.dumps({
            "sql": "SELECT COUNT(*) AS total FROM claims",
            "explanation": "Counts all claims",
            "confidence": 0.9,
        })

    monkeypatch.setattr(
        "app.services.org_sql_pipeline.groq_client.generate",
        _generate,
    )


@pytest.fixture
def fake_exec_success(monkeypatch):
    """Patch _execute_sql to return one row."""
    rows = [{"total": 42}]

    async def _exec(self, sql, conn_row, org_id):
        return rows, None

    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline
    monkeypatch.setattr(OrgSQLGenerationPipeline, "_execute_sql", _exec)


@pytest.fixture
def fake_exec_error(monkeypatch):
    """Patch _execute_sql to return an error on first call, then succeed."""
    calls = {"n": 0}
    rows = [{"total": 5}]

    async def _exec(self, sql, conn_row, org_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return None, "Table 'x' doesn't exist"
        return rows, None

    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline
    monkeypatch.setattr(OrgSQLGenerationPipeline, "_execute_sql", _exec)


# ── Tests: legacy fallback ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_legacy_fallback_when_no_connection_id():
    """pipeline.run() with connection_id=None returns legacy_fallback=True."""
    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="How many claims?",
        org_id="org-x",
        connection_id=None,
        session_id=None,
        user_id="u-1",
    )
    assert result.legacy_fallback is True
    assert result.success is False


# ── Tests: successful org path ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_successful_pipeline(fake_repo, fake_schema, fake_groq_sql, fake_exec_success):
    """Full happy-path: LLM → sanitize → execute → narrate → audit."""
    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="How many claims in total?",
        org_id="org-aaa",
        connection_id="conn-111",
        session_id="sess-1",
        user_id="u-1",
        narrate=True,
    )

    assert result.success is True
    assert result.data == [{"total": 42}]
    assert result.row_count == 1
    assert result.sql_query is not None
    assert "SELECT" in result.sql_query.upper()
    assert result.confidence > 0
    assert result.query_id is not None
    assert result.error is None


@pytest.mark.asyncio
async def test_narration_disabled(fake_repo, fake_schema, fake_groq_sql, fake_exec_success):
    """narrate=False skips the second LLM call; answer is None."""
    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="Total claims?",
        org_id="org-aaa",
        connection_id="conn-111",
        session_id=None,
        user_id="u-1",
        narrate=False,
    )

    assert result.success is True
    assert result.answer is None


# ── Tests: retry on execution error ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_retry_on_sql_execution_error(fake_repo, fake_schema, fake_groq_sql, fake_exec_error):
    """Pipeline retries after execution error and succeeds on second attempt."""
    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="How many claims?",
        org_id="org-aaa",
        connection_id="conn-111",
        session_id=None,
        user_id="u-1",
        narrate=False,
    )

    assert result.success is True
    assert result.data == [{"total": 5}]


# ── Tests: sanitizer blocking ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pipeline_blocked_by_sanitizer(fake_repo, fake_schema, monkeypatch):
    """LLM returns a DROP statement → sanitizer blocks it → error result."""
    async def _bad_sql(*args, **kwargs):
        return json.dumps({
            "sql": "DROP TABLE claims",
            "explanation": "evil",
            "confidence": 0.1,
        })

    monkeypatch.setattr("app.services.org_sql_pipeline.groq_client.generate", _bad_sql)

    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="Drop the claims table",
        org_id="org-aaa",
        connection_id="conn-111",
        session_id=None,
        user_id="u-1",
        narrate=False,
    )

    assert result.success is False
    assert result.error is not None
    assert "DDL" in result.error or "sanitizer" in result.error.lower()


# ── Tests: LLM parse failure ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pipeline_llm_parse_failure(fake_repo, fake_schema, monkeypatch):
    """LLM returns unparseable prose → success=False with descriptive error."""
    async def _prose(*args, **kwargs):
        return "Sure! I would use SELECT * FROM claims to answer that."

    monkeypatch.setattr("app.services.org_sql_pipeline.groq_client.generate", _prose)

    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="How many claims?",
        org_id="org-aaa",
        connection_id="conn-111",
        session_id=None,
        user_id="u-1",
        narrate=False,
    )

    assert result.success is False
    assert result.error is not None


# ── Tests: connection not found ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pipeline_connection_not_found(monkeypatch):
    """get_by_id returns None → error result."""
    mock_repo = MagicMock()
    mock_repo.get_by_id = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "app.services.org_sql_pipeline.OrgConnectionRepository",
        lambda pool: mock_repo,
    )
    mock_audit = MagicMock()
    mock_audit.log = AsyncMock(return_value="audit-x")
    monkeypatch.setattr(
        "app.services.org_sql_pipeline.QueryAuditRepository",
        lambda pool: mock_audit,
    )

    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )
    result = await pipeline.run(
        query="Anything?",
        org_id="org-aaa",
        connection_id="nonexistent",
        session_id=None,
        user_id="u-1",
        narrate=False,
    )

    assert result.success is False
    assert "not found" in result.error.lower()


# ── Tests: infrastructure unavailable ────────────────────────────────────────

@pytest.mark.asyncio
async def test_pipeline_no_infrastructure():
    """All infrastructure None → error result."""
    from app.services.org_sql_pipeline import OrgSQLGenerationPipeline

    pipeline = OrgSQLGenerationPipeline(
        platform_pool=None,
        connection_manager=None,
        crypto=None,
    )
    result = await pipeline.run(
        query="Total claims?",
        org_id="org-x",
        connection_id="conn-1",
        session_id=None,
        user_id="u-1",
    )
    assert result.success is False
    assert "infrastructure" in result.error.lower()


# ── Tests: compact DDL builder ────────────────────────────────────────────────

def test_compact_ddl_top_n():
    """_compact_ddl respects MAX_SCHEMA_TABLES and sorts by row count."""
    from app.services.org_sql_pipeline import _compact_ddl

    schema = {
        "db_type": "mysql",
        "database": "his",
        "tables": [
            {"name": "small", "estimated_rows": 10, "columns": [{"name": "id", "type": "INT", "nullable": False, "key": "PRI"}]},
            {"name": "large", "estimated_rows": 99999, "columns": [{"name": "id", "type": "INT", "nullable": False, "key": "PRI"}]},
            {"name": "mid", "estimated_rows": 500, "columns": []},
        ],
    }
    ddl = _compact_ddl(schema, max_tables=2)
    # large should appear before small (sorted by rows desc)
    assert ddl.index("large") < ddl.index("mid")
    assert "small" not in ddl  # capped at 2


# ── Tests: PII redaction ──────────────────────────────────────────────────────

def test_pii_redaction_email():
    from app.services.org_sql_pipeline import _redact_pii
    text = "Contact admin@hayok.ng for help"
    assert "[REDACTED_EMAIL]" in _redact_pii(text)
    assert "@" not in _redact_pii(text)


def test_pii_redaction_phone():
    from app.services.org_sql_pipeline import _redact_pii
    text = "Call 08012345678 now"
    assert "[REDACTED_PHONE]" in _redact_pii(text)


def test_pii_no_false_positives():
    """Normal numbers like claim amounts should NOT be redacted."""
    from app.services.org_sql_pipeline import _redact_pii
    text = "Total claims: 1500. Average amount: 25000."
    result = _redact_pii(text)
    assert "1500" in result
    assert "25000" in result


# ── Tests: _parse_llm_response ────────────────────────────────────────────────

def test_parse_llm_valid_json():
    from app.services.org_sql_pipeline import _parse_llm_response
    raw = '{"sql": "SELECT 1", "explanation": "test", "confidence": 0.8}'
    sql, expl, conf = _parse_llm_response(raw)
    assert sql == "SELECT 1"
    assert conf == 0.8


def test_parse_llm_with_code_fence():
    from app.services.org_sql_pipeline import _parse_llm_response
    raw = '```json\n{"sql": "SELECT 2", "explanation": "x", "confidence": 0.5}\n```'
    sql, _, _ = _parse_llm_response(raw)
    assert sql == "SELECT 2"


def test_parse_llm_regex_fallback():
    from app.services.org_sql_pipeline import _parse_llm_response
    raw = 'Here is your query: {"sql": "SELECT 3", "confidence": 0.4}'
    sql, _, _ = _parse_llm_response(raw)
    assert sql is not None


def test_parse_llm_garbage():
    from app.services.org_sql_pipeline import _parse_llm_response
    sql, expl, conf = _parse_llm_response("I cannot help with that.")
    assert sql is None
    assert conf == 0.0
