"""
Tests for IsolationGuard - state filter injection and verification.
"""
import pytest
from app.core.isolation_guard import IsolationGuard
from app.models.state_models import StateConfig


@pytest.fixture
def guard():
    return IsolationGuard()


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


@pytest.fixture
def kano():
    return StateConfig(
        name="Kano State",
        code="kano",
        region="North-West",
        capital="Kano",
        db_filter="Kano",
        hospitals=["Aminu Kano Teaching Hospital"],
        health_context="Test context",
    )


class TestVerify:
    def test_valid_query_with_state_filter(self, guard, zamfara):
        sql = """
        SELECT COUNT(DISTINCT c.id) AS total_claims
        FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name LIKE '%Zamfara%'
        """
        is_valid, error = guard.verify(sql, zamfara)
        assert is_valid is True
        assert error is None

    def test_missing_state_filter(self, guard, zamfara):
        sql = "SELECT COUNT(*) FROM claims"
        is_valid, error = guard.verify(sql, zamfara)
        assert is_valid is False
        assert "Missing state filter" in error

    def test_wrong_state_filter(self, guard, zamfara):
        sql = """
        SELECT COUNT(*) FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name LIKE '%Kano%'
        """
        is_valid, error = guard.verify(sql, zamfara)
        assert is_valid is False
        assert "wrong state" in error.lower()

    def test_empty_sql(self, guard, zamfara):
        is_valid, error = guard.verify("", zamfara)
        assert is_valid is False

    def test_non_select_query(self, guard, zamfara):
        is_valid, error = guard.verify("DELETE FROM claims", zamfara)
        assert is_valid is False
        assert "SELECT" in error

    def test_cross_state_not_like(self, guard, zamfara):
        sql = """
        SELECT COUNT(*) FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name NOT LIKE '%Zamfara%'
        """
        is_valid, error = guard.verify(sql, zamfara)
        assert is_valid is False
        assert "Cross-state" in error

    def test_cross_state_not_equal(self, guard, zamfara):
        sql = """
        SELECT COUNT(*) FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name != 'Zamfara'
        """
        is_valid, error = guard.verify(sql, zamfara)
        assert is_valid is False

    def test_equality_filter_accepted(self, guard, zamfara):
        sql = """
        SELECT COUNT(*) FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name = 'Zamfara'
        """
        is_valid, error = guard.verify(sql, zamfara)
        assert is_valid is True


class TestInject:
    def test_inject_into_simple_query(self, guard, zamfara):
        sql = "SELECT COUNT(*) FROM claims"
        result = guard.inject(sql, zamfara)
        assert "JOIN users u ON claims.user_id = u.id" in result
        assert "JOIN states s ON u.state = s.id" in result
        assert "Zamfara" in result

    def test_inject_with_alias(self, guard, zamfara):
        sql = "SELECT COUNT(*) FROM claims c WHERE c.status = 1"
        result = guard.inject(sql, zamfara)
        assert "JOIN users u ON c.user_id = u.id" in result
        assert "Zamfara" in result

    def test_inject_preserves_existing_where(self, guard, zamfara):
        sql = "SELECT COUNT(*) FROM claims c WHERE c.status = 1"
        result = guard.inject(sql, zamfara)
        assert "c.status = 1" in result
        assert "Zamfara" in result

    def test_no_double_inject(self, guard, zamfara):
        sql = """
        SELECT COUNT(*) FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name LIKE '%Zamfara%'
        """
        result = guard.inject(sql, zamfara)
        # Should return unchanged since already valid
        assert result.count("JOIN users") == 1
        assert result.count("JOIN states") == 1

    def test_inject_with_group_by(self, guard, zamfara):
        sql = "SELECT status, COUNT(*) FROM claims c GROUP BY status"
        result = guard.inject(sql, zamfara)
        assert "Zamfara" in result
        assert "GROUP BY" in result


class TestEnforce:
    def test_enforce_already_valid(self, guard, zamfara):
        sql = """
        SELECT COUNT(*) FROM claims c
        JOIN users u ON c.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name LIKE '%Zamfara%'
        """
        final, verified, error = guard.enforce(sql, zamfara)
        assert verified is True
        assert error is None

    def test_enforce_injects_and_verifies(self, guard, zamfara):
        sql = "SELECT COUNT(*) FROM claims"
        final, verified, error = guard.enforce(sql, zamfara)
        assert verified is True
        assert "Zamfara" in final

    def test_enforce_different_states_different_filters(self, guard, zamfara, kano):
        sql = "SELECT COUNT(*) FROM claims"
        final_z, verified_z, _ = guard.enforce(sql, zamfara)
        final_k, verified_k, _ = guard.enforce(sql, kano)
        assert "Zamfara" in final_z
        assert "Kano" in final_k
        assert "Kano" not in final_z
        assert "Zamfara" not in final_k
