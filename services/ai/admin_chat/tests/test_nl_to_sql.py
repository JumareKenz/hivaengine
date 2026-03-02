"""
Tests for StateAwareSQLEngine - state-aware SQL generation.
"""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from app.core.nl_to_sql import StateAwareSQLEngine
from app.models.state_models import StateConfig


@pytest.fixture
def engine():
    return StateAwareSQLEngine()


@pytest.fixture
def zamfara():
    return StateConfig(
        name="Zamfara State",
        code="zamfara",
        region="North-West",
        capital="Gusau",
        db_filter="Zamfara",
        hospitals=["Federal Medical Centre Gusau"],
        health_context="Test context",
    )


class TestExtractSQL:
    def test_extract_from_code_block(self, engine):
        response = """Here is the SQL:
```sql
SELECT COUNT(*) FROM claims
```
"""
        result = engine._extract_sql(response)
        assert result == "SELECT COUNT(*) FROM claims"

    def test_extract_bare_select(self, engine):
        response = "SELECT COUNT(*) FROM claims WHERE status = 1;"
        result = engine._extract_sql(response)
        assert result == "SELECT COUNT(*) FROM claims WHERE status = 1"

    def test_extract_with_preamble(self, engine):
        response = "Based on your question, here is the query:\nSELECT COUNT(*) FROM claims;"
        result = engine._extract_sql(response)
        assert result == "SELECT COUNT(*) FROM claims"

    def test_extract_none_for_no_sql(self, engine):
        response = "I cannot generate SQL for that question."
        result = engine._extract_sql(response)
        assert result is None

    def test_extract_empty(self, engine):
        assert engine._extract_sql("") is None
        assert engine._extract_sql(None) is None


class TestGenerate:
    @pytest.mark.asyncio
    async def test_generate_success(self, engine, zamfara):
        """Test full pipeline with mocked Groq and validators"""
        mock_sql = """SELECT COUNT(DISTINCT c.id) AS total_claims
FROM claims c
JOIN users u ON c.user_id = u.id
JOIN states s ON u.state = s.id
WHERE s.name LIKE '%Zamfara%'"""

        with patch("app.core.nl_to_sql.groq_client") as mock_groq, \
             patch("app.core.nl_to_sql.sql_validator") as mock_validator, \
             patch("app.core.nl_to_sql.sql_rewriter") as mock_rewriter, \
             patch("app.core.nl_to_sql.sql_generator") as mock_gen:

            mock_groq.generate = AsyncMock(return_value=f"```sql\n{mock_sql}\n```")
            mock_validator.validate.return_value = (True, None)
            mock_rewriter.rewrite.return_value = (mock_sql, False, None)
            mock_gen._get_schema_info = AsyncMock(return_value={})
            mock_gen._format_schema_for_prompt.return_value = "Schema not available."

            result = await engine.generate("total claims", zamfara)

            assert result["sql"] is not None
            assert result["isolation_verified"] is True
            assert result["error"] is None
            assert "Zamfara" in result["sql"]

    @pytest.mark.asyncio
    async def test_generate_validation_failure(self, engine, zamfara):
        """Test that validation failures are reported"""
        with patch("app.core.nl_to_sql.groq_client") as mock_groq, \
             patch("app.core.nl_to_sql.sql_validator") as mock_validator, \
             patch("app.core.nl_to_sql.sql_generator") as mock_gen:

            mock_groq.generate = AsyncMock(return_value="SELECT * FROM claims")
            mock_validator.validate.return_value = (False, "SELECT * is forbidden")
            mock_gen._get_schema_info = AsyncMock(return_value={})
            mock_gen._format_schema_for_prompt.return_value = ""

            result = await engine.generate("show all claims", zamfara)

            assert result["error"] is not None
            assert "validation failed" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_generate_groq_failure(self, engine, zamfara):
        """Test graceful handling of Groq API failure"""
        with patch("app.core.nl_to_sql.groq_client") as mock_groq, \
             patch("app.core.nl_to_sql.sql_generator") as mock_gen:

            mock_groq.generate = AsyncMock(side_effect=RuntimeError("API down"))
            mock_gen._get_schema_info = AsyncMock(return_value={})
            mock_gen._format_schema_for_prompt.return_value = ""

            result = await engine.generate("total claims", zamfara)

            assert result["error"] is not None
            assert result["sql"] is None
