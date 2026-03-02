"""
SQL Accuracy Audit - Verify generated SQL matches expected patterns.
Tests the NL-to-SQL pipeline produces correct, state-isolated queries.
"""
import pytest
import re
from unittest.mock import AsyncMock, patch
from app.core.nl_to_sql import StateAwareSQLEngine
from app.core.isolation_guard import IsolationGuard
from app.core.state_context import StateContextBuilder
from app.core.degradation import DegradationStrategy
from app.models.state_models import StateConfig


@pytest.fixture
def zamfara():
    return StateConfig(
        name="Zamfara State", code="zamfara", region="North-West",
        capital="Gusau", db_filter="Zamfara", hospitals=[], health_context="",
    )


@pytest.fixture
def kano():
    return StateConfig(
        name="Kano State", code="kano", region="North-West",
        capital="Kano", db_filter="Kano", hospitals=[], health_context="",
    )


@pytest.fixture
def guard():
    return IsolationGuard()


class TestSQLPatternAccuracy:
    """Verify generated SQL follows expected patterns"""

    VALIDATION_CASES = [
        {
            "query": "total claims",
            "must_contain": ["COUNT", "claims", "JOIN users", "JOIN states", "Zamfara"],
            "must_not_contain": ["DELETE", "DROP", "INSERT", "UPDATE"],
        },
        {
            "query": "claims by status",
            "must_contain": ["status", "GROUP BY", "claims", "Zamfara"],
            "must_not_contain": ["DELETE", "DROP"],
        },
        {
            "query": "average cost by hospital",
            "must_contain": ["AVG", "claims", "Zamfara"],
            "must_not_contain": ["DELETE", "DROP"],
        },
        {
            "query": "top 5 diagnoses",
            "must_contain": ["LIMIT", "claims", "Zamfara"],
            "must_not_contain": ["DELETE", "DROP"],
        },
    ]

    @pytest.mark.asyncio
    async def test_generated_sql_patterns(self, zamfara):
        """Test that generated SQL matches expected patterns for common queries"""
        engine = StateAwareSQLEngine()

        for case in self.VALIDATION_CASES:
            # Mock Groq to return reasonable SQL
            sql = self._build_mock_sql(case, zamfara)

            with patch("app.core.nl_to_sql.groq_client") as mock_groq, \
                 patch("app.core.nl_to_sql.sql_validator") as mock_validator, \
                 patch("app.core.nl_to_sql.sql_rewriter") as mock_rewriter, \
                 patch("app.core.nl_to_sql.sql_generator") as mock_gen:

                mock_groq.generate = AsyncMock(return_value=f"```sql\n{sql}\n```")
                mock_validator.validate.return_value = (True, None)
                mock_rewriter.rewrite.return_value = (sql, False, None)
                mock_gen._get_schema_info = AsyncMock(return_value={})
                mock_gen._format_schema_for_prompt.return_value = ""

                result = await engine.generate(case["query"], zamfara)

                assert result["isolation_verified"], (
                    f"Query '{case['query']}' failed isolation: {result.get('error')}"
                )

                final_sql = result["sql"]
                for pattern in case["must_contain"]:
                    assert pattern.lower() in final_sql.lower(), (
                        f"'{pattern}' not in SQL for '{case['query']}': {final_sql}"
                    )
                for pattern in case["must_not_contain"]:
                    assert pattern.lower() not in final_sql.lower(), (
                        f"Forbidden '{pattern}' in SQL for '{case['query']}': {final_sql}"
                    )

    def _build_mock_sql(self, case: dict, state: StateConfig) -> str:
        """Build mock SQL that matches the expected pattern"""
        query = case["query"].lower()

        if "total claims" in query:
            return (
                f"SELECT COUNT(DISTINCT c.id) AS total_claims "
                f"FROM claims c "
                f"JOIN users u ON c.user_id = u.id "
                f"JOIN states s ON u.state = s.id "
                f"WHERE s.name LIKE '%{state.db_filter}%'"
            )
        elif "by status" in query:
            return (
                f"SELECT c.status, COUNT(DISTINCT c.id) AS claim_count "
                f"FROM claims c "
                f"JOIN users u ON c.user_id = u.id "
                f"JOIN states s ON u.state = s.id "
                f"WHERE s.name LIKE '%{state.db_filter}%' "
                f"GROUP BY c.status"
            )
        elif "average cost" in query:
            return (
                f"SELECT AVG(c.total_cost) AS avg_cost "
                f"FROM claims c "
                f"JOIN users u ON c.user_id = u.id "
                f"JOIN states s ON u.state = s.id "
                f"WHERE s.name LIKE '%{state.db_filter}%'"
            )
        elif "top 5" in query:
            return (
                f"SELECT d.name, COUNT(DISTINCT c.id) AS claim_count "
                f"FROM claims c "
                f"JOIN users u ON c.user_id = u.id "
                f"JOIN states s ON u.state = s.id "
                f"WHERE s.name LIKE '%{state.db_filter}%' "
                f"GROUP BY d.name ORDER BY claim_count DESC LIMIT 5"
            )
        return f"SELECT 1 FROM claims c JOIN users u ON c.user_id = u.id JOIN states s ON u.state = s.id WHERE s.name LIKE '%{state.db_filter}%'"


class TestStateIsolationAccuracy:
    """Verify state filter is always correct for each state"""

    def test_each_state_gets_own_filter(self, guard, zamfara, kano):
        """Each state must get its own unique filter"""
        sql_z = "SELECT COUNT(*) FROM claims"
        sql_k = "SELECT COUNT(*) FROM claims"

        injected_z = guard.inject(sql_z, zamfara)
        injected_k = guard.inject(sql_k, kano)

        assert "Zamfara" in injected_z
        assert "Kano" not in injected_z
        assert "Kano" in injected_k
        assert "Zamfara" not in injected_k

    def test_filter_survives_rewriter(self, zamfara):
        """State filter should survive SQL rewriter transformations"""
        from app.services.sql_rewriter import sql_rewriter

        sql = (
            "SELECT COUNT(DISTINCT c.id) FROM claims c "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%Zamfara%' "
            "GROUP BY c.status"
        )

        rewritten, was_rewritten, error = sql_rewriter.rewrite(sql, "claims by status")

        # State filter must survive
        final = rewritten or sql
        assert "Zamfara" in final

    def test_injection_idempotent(self, guard, zamfara):
        """Injecting filter twice should not double the filter"""
        sql = "SELECT COUNT(*) FROM claims"
        once = guard.inject(sql, zamfara)
        twice = guard.inject(once, zamfara)

        # Should have exactly one state filter
        assert twice.count("Zamfara") == 1
        assert twice.count("JOIN users") == 1
        assert twice.count("JOIN states") == 1


class TestContextBuilderAccuracy:
    """Verify state context builder produces correct prompts"""

    def test_system_prompt_contains_state(self, zamfara):
        builder = StateContextBuilder()
        prompt = builder.build_system_prompt(zamfara)

        assert "Zamfara State" in prompt
        assert "North-West" in prompt
        assert "Zamfara" in prompt  # db_filter

    def test_sql_context_contains_join_path(self, zamfara):
        builder = StateContextBuilder()
        context = builder.build_sql_context(zamfara)

        assert "JOIN users" in context
        assert "JOIN states" in context
        assert "Zamfara" in context

    def test_user_prompt_combines_all(self, zamfara):
        builder = StateContextBuilder()
        prompt = builder.build_user_prompt("total claims", zamfara, "SCHEMA")

        assert "total claims" in prompt
        assert "Zamfara" in prompt
        assert "SCHEMA" in prompt
        assert "MySQL SELECT query" in prompt


class TestCachedPatternAccuracy:
    """Verify cached degradation patterns are correct SQL"""

    ALL_STATES = ["zamfara", "kano", "kaduna", "katsina", "sokoto",
                  "kebbi", "niger", "jigawa", "bauchi"]

    def test_all_cached_patterns_valid_sql(self):
        """Every cached pattern must produce valid SQL"""
        strategy = DegradationStrategy()
        guard = IsolationGuard()

        for state_code in self.ALL_STATES:
            state = StateConfig(
                name=f"{state_code.title()} State",
                code=state_code,
                region="test",
                capital="test",
                db_filter=state_code.title(),
                hospitals=[],
                health_context="",
            )

            for query in ["total claims", "claims by status",
                         "how many providers", "total enrollees"]:
                cached = strategy.find_cached_pattern(query, state)
                assert cached is not None, f"No pattern for '{query}'"

                sql = cached["sql"]
                # Must start with SELECT
                assert sql.strip().upper().startswith("SELECT")
                # Must contain state filter
                assert state.db_filter in sql
                # Must pass isolation guard
                is_valid, error = guard.verify(sql, state)
                assert is_valid, (
                    f"Cached SQL for '{query}' in {state_code} "
                    f"failed isolation: {error}\nSQL: {sql}"
                )
