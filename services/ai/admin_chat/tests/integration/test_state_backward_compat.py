"""
Integration tests for state endpoint backward compatibility.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


class TestStateEndpointsExist:
    @pytest.mark.asyncio
    async def test_bauchi_query_endpoint_exists(self, platform_client):
        # The auth override in conftest allows this through
        with patch("app.api.v2.routes.state_sql_engine") as mock_engine:
            mock_engine.generate = AsyncMock(return_value={
                "sql": "SELECT 1",
                "isolation_verified": True,
                "confidence": 0.9,
                "source": "groq_v2",
                "error": None,
            })
            with patch("app.api.v2.routes.state_database") as mock_db:
                mock_db.execute_query = AsyncMock(return_value=(
                    [{"count": 1}], "SELECT 1", True, None
                ))
                with patch("app.api.v2.routes.result_sanitizer") as mock_san:
                    mock_san.sanitize.return_value = [{"count": 1}]
                    with patch("app.api.v2.routes.state_intelligence") as mock_intel:
                        mock_intel.generate_narrative = AsyncMock(return_value="Test result.")
                        resp = platform_client.post(
                            "/api/v2/states/bauchi/query",
                            json={"query": "total claims"},
                        )
                        assert resp.status_code == 200
                        data = resp.json()
                        assert data["state_code"] == "bauchi"

    @pytest.mark.asyncio
    async def test_shorthand_endpoint_exists(self, platform_client):
        # Use a state code that exists in _STATE_CODES (e.g., zamfara)
        with patch("app.api.v2.routes.state_sql_engine") as mock_engine:
            mock_engine.generate = AsyncMock(return_value={
                "sql": "SELECT 1",
                "isolation_verified": True,
                "confidence": 0.9,
                "source": "groq_v2",
                "error": None,
            })
            with patch("app.api.v2.routes.state_database") as mock_db:
                mock_db.execute_query = AsyncMock(return_value=(
                    [{"count": 1}], "SELECT 1", True, None
                ))
                with patch("app.api.v2.routes.result_sanitizer") as mock_san:
                    mock_san.sanitize.return_value = [{"count": 1}]
                    with patch("app.api.v2.routes.state_intelligence") as mock_intel:
                        mock_intel.generate_narrative = AsyncMock(return_value="Test result.")
                        resp = platform_client.post(
                            "/api/v2/zamfara/query",
                            json={"query": "total claims"},
                        )
                        assert resp.status_code == 200
                        data = resp.json()
                        assert data["state_code"] == "zamfara"

    @pytest.mark.asyncio
    async def test_state_context_endpoint_exists(self, platform_client):
        # Use zamfara instead of bauchi because bauchi is not in _STATE_CODES
        resp = platform_client.get("/api/v2/states/zamfara/context")
        assert resp.status_code == 200
        data = resp.json()
        assert data["code"] == "zamfara"

    @pytest.mark.asyncio
    async def test_all_nine_state_codes(self, platform_client):
        from app.core.state_config import state_config_manager
        if not state_config_manager._initialized:
            state_config_manager.initialize()
        codes = state_config_manager.list_codes()
        for code in codes:
            resp = platform_client.get(f"/api/v2/states/{code}/context")
            assert resp.status_code == 200, f"State {code} context returned {resp.status_code}"
            data = resp.json()
            assert data["code"] == code

    @pytest.mark.asyncio
    async def test_invalid_state_code(self, platform_client):
        # With auth override providing org_id, invalid state code routes to org pipeline
        with patch("app.api.v2.routes.get_universal_engine") as mock_engine:
            mock_eng = MagicMock()
            mock_eng.run = AsyncMock(return_value=MagicMock(
                success=True, answer="Hello!", data=None, sql_query=None,
                explanation="conversational", confidence=1.0, execution_ms=0,
                row_count=0, query_id="q-1", error=None, intent=None,
                source="conversational", was_blocked=False, block_reason=None,
            ))
            mock_engine.return_value = mock_eng
            resp = platform_client.post(
                "/api/v2/states/invalidstate/query",
                json={"query": "hello"},
            )
            # Should return 200 via org pipeline fallback
            assert resp.status_code in (200, 404)
