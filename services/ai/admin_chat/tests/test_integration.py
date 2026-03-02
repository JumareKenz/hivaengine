"""
Integration tests for the v2 state-isolated API.
Tests full pipeline with mocked DB and LLM dependencies.
"""
import pytest
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient


def _mock_auth():
    return {"user_id": "admin", "auth_method": "none", "authenticated": True}


@pytest.fixture
def state_config_setup():
    """Initialize state config before importing the app"""
    from app.core.state_config import state_config_manager
    if not state_config_manager._initialized:
        state_config_manager.initialize()
    return state_config_manager


@pytest.fixture
def client(state_config_setup):
    """Create test client with auth bypassed"""
    from fastapi import FastAPI
    from app.api.v2.routes import router as v2_router
    from app.api.middleware import AuditMiddleware
    from app.api.dependencies import authenticate

    app = FastAPI()
    app.add_middleware(AuditMiddleware)
    app.include_router(v2_router, prefix="/api/v2")

    # Override auth dependency
    app.dependency_overrides[authenticate] = _mock_auth

    yield TestClient(app)

    app.dependency_overrides.clear()


class TestListStates:
    def test_list_states_returns_9(self, client):
        resp = client.get("/api/v2/states")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 9
        codes = [s["code"] for s in data["states"]]
        assert "zamfara" in codes
        assert "kano" in codes
        assert "bauchi" in codes

    def test_list_states_structure(self, client):
        resp = client.get("/api/v2/states")
        assert resp.status_code == 200
        data = resp.json()
        for state in data["states"]:
            assert "code" in state
            assert "name" in state
            assert "region" in state
            assert "capital" in state


class TestGetStateContext:
    def test_valid_state(self, client):
        resp = client.get("/api/v2/states/zamfara/context")
        assert resp.status_code == 200
        data = resp.json()
        assert data["code"] == "zamfara"
        assert data["name"] == "Zamfara State"
        assert data["region"] == "North-West"
        assert len(data["hospitals"]) > 0

    def test_invalid_state(self, client):
        resp = client.get("/api/v2/states/lagos/context")
        assert resp.status_code == 404

    def test_case_insensitive(self, client):
        resp = client.get("/api/v2/states/ZAMFARA/context")
        assert resp.status_code == 200
        assert resp.json()["code"] == "zamfara"


class TestStateQuery:
    def test_query_pipeline_success(self, client):
        """Test full query pipeline with mocked dependencies"""
        mock_results = [
            {"Total Claims": 1500, "Status": "approved"},
            {"Total Claims": 300, "Status": "pending"},
        ]

        with patch("app.api.v2.routes.state_sql_engine") as mock_engine, \
             patch("app.api.v2.routes.state_database") as mock_db, \
             patch("app.api.v2.routes.state_intelligence") as mock_intel, \
             patch("app.api.v2.routes.result_sanitizer") as mock_sanitizer:

            mock_engine.generate = AsyncMock(return_value={
                "sql": "SELECT COUNT(*) FROM claims c JOIN users u ON c.user_id = u.id JOIN states s ON u.state = s.id WHERE s.name LIKE '%Zamfara%'",
                "isolation_verified": True,
                "confidence": 0.85,
                "source": "groq_v2",
                "error": None,
            })
            mock_db.execute_query = AsyncMock(return_value=(
                mock_results, "SELECT ...", True, None
            ))
            mock_sanitizer.sanitize.return_value = mock_results
            mock_intel.generate_narrative = AsyncMock(
                return_value="Zamfara State has 1,800 total claims."
            )

            resp = client.post(
                "/api/v2/states/zamfara/query",
                json={"query": "total claims by status"},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["state_code"] == "zamfara"
            assert data["isolation_verified"] is True
            assert data["row_count"] == 2

    def test_query_isolation_failure_blocked(self, client):
        """Test that isolation failures block query execution"""
        with patch("app.api.v2.routes.state_sql_engine") as mock_engine:
            mock_engine.generate = AsyncMock(return_value={
                "sql": "SELECT COUNT(*) FROM claims",
                "isolation_verified": False,
                "confidence": 0.2,
                "source": "groq_v2",
                "error": "State isolation could not be verified",
            })

            resp = client.post(
                "/api/v2/states/zamfara/query",
                json={"query": "total claims"},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is False
            assert data["isolation_verified"] is False
            assert "isolation" in data["error"].lower()

    def test_query_invalid_state(self, client):
        resp = client.post(
            "/api/v2/states/lagos/query",
            json={"query": "total claims"},
        )
        assert resp.status_code == 404


class TestAuditMiddleware:
    def test_query_id_header(self, client):
        resp = client.get("/api/v2/states")
        assert "x-query-id" in resp.headers
        assert "x-execution-time-ms" in resp.headers
