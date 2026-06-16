"""
Unit tests for the org-code branch added to POST /api/v2/states/{state_code}/query.

Tests that:
 - Known state codes still hit the state pipeline (existing behaviour unchanged).
 - Unknown codes with an org JWT route to _handle_org_query.
 - Unknown codes with no org_id still return 404.
 - _handle_org_query returns a well-formed StateQueryResponse on success.
 - _handle_org_query returns a clear error when no primary connection exists.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_auth(org_id="org-abc", org_name="Claimify Providers", state_code="CLAIMIFY"):
    return {
        "user_id": "user-1",
        "org_id": org_id,
        "org_name": org_name,
        "org_role": "org_admin",
        "state_code": state_code,
        "auth_method": "rs256_jwt",
        "authenticated": True,
    }


def _make_engine_result(success=True, answer="Found 5 users.", data=None, sql="SELECT 1",
                           confidence=0.9, error=None, row_count=None):
    from app.core.universal_nl2sql import UniversalQueryResult
    return UniversalQueryResult(
        success=success,
        answer=answer,
        data=data if data is not None else [{"count": 5}],
        sql_query=sql,
        explanation="test",
        confidence=confidence,
        execution_ms=42,
        row_count=row_count if row_count is not None else 1,
        query_id="qid-1",
        error=error,
        intent="other",
        source="groq_v2",
        was_blocked=False,
        block_reason=None,
    )


# ---------------------------------------------------------------------------
# _handle_org_query — isolated unit tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_handle_org_query_success():
    """Happy path: primary connection exists, universal engine succeeds."""
    import app.api.v2.routes as routes_mod
    from app.models.query_models import StateQueryRequest

    request = StateQueryRequest(query="how many users", include_visualization=False, include_analytics=False)

    engine_result = _make_engine_result()

    mock_engine = MagicMock()
    mock_engine.run = AsyncMock(return_value=engine_result)

    with patch.object(routes_mod, "get_universal_engine", return_value=mock_engine), \
         patch.object(routes_mod, "is_platform_db_available", return_value=True):

        result = await routes_mod._handle_org_query(
            org_code="claimify",
            org_name="Claimify Providers",
            org_id="org-abc",
            request=request,
            query_id="qid-1",
            start_time=0.0,
        )

    assert result.success is True
    assert result.state_code == "claimify"
    assert result.state_name == "Claimify Providers"
    assert result.summary == "Found 5 users."
    assert result.confidence == 0.9
    assert result.error is None
    assert result.row_count == 1


@pytest.mark.asyncio
async def test_handle_org_query_no_primary_connection():
    """No primary connection → clear error, not a crash."""
    import app.api.v2.routes as routes_mod
    from app.models.query_models import StateQueryRequest

    request = StateQueryRequest(query="anything", include_visualization=False, include_analytics=False)

    mock_engine = MagicMock()
    from app.core.universal_nl2sql import UniversalQueryResult
    mock_engine.run = AsyncMock(return_value=UniversalQueryResult(
        success=False,
        answer=None,
        data=None,
        sql_query=None,
        explanation=None,
        confidence=0.0,
        execution_ms=0,
        row_count=0,
        query_id=None,
        error="No primary database is configured for your organisation. Register a database connection first.",
        intent=None,
        source=None,
        was_blocked=False,
        block_reason=None,
    ))

    with patch.object(routes_mod, "get_universal_engine", return_value=mock_engine), \
         patch.object(routes_mod, "is_platform_db_available", return_value=True):

        result = await routes_mod._handle_org_query(
            org_code="claimify",
            org_name="Claimify Providers",
            org_id="org-abc",
            request=request,
            query_id="qid-1",
            start_time=0.0,
        )

    assert result.success is False
    assert result.state_code == "claimify"
    assert "No primary database" in result.error


@pytest.mark.asyncio
async def test_handle_org_query_pipeline_exception():
    """Engine raises → graceful error response, not 500."""
    import app.api.v2.routes as routes_mod
    from app.models.query_models import StateQueryRequest

    request = StateQueryRequest(query="anything", include_visualization=False, include_analytics=False)

    mock_engine = MagicMock()
    mock_engine.run = AsyncMock(side_effect=RuntimeError("DB timeout"))

    with patch.object(routes_mod, "get_universal_engine", return_value=mock_engine), \
         patch.object(routes_mod, "is_platform_db_available", return_value=True):

        result = await routes_mod._handle_org_query(
            org_code="claimify",
            org_name="Claimify Providers",
            org_id="org-abc",
            request=request,
            query_id="qid-1",
            start_time=0.0,
        )

    assert result.success is False
    assert "DB timeout" in result.error


# ---------------------------------------------------------------------------
# state_query routing — integration-level (mocked dependencies)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_state_query_unknown_code_with_org_id_routes_to_org_pipeline():
    """Unknown state_code + org JWT → universal engine, not 404."""
    import app.api.v2.routes as routes_mod
    from app.models.query_models import StateQueryRequest

    request = StateQueryRequest(query="show me claim count", include_visualization=False, include_analytics=False)
    fake_http_request = MagicMock()
    fake_http_request.state.query_id = "qid-test"

    engine_result = _make_engine_result()

    mock_engine = MagicMock()
    mock_engine.run = AsyncMock(return_value=engine_result)

    # state_config_manager.validate_state_code("claimify") must return False
    mock_scm = MagicMock()
    mock_scm.validate_state_code = MagicMock(return_value=False)

    with patch.object(routes_mod, "state_config_manager", mock_scm), \
         patch.object(routes_mod, "get_universal_engine", return_value=mock_engine), \
         patch.object(routes_mod, "is_platform_db_available", return_value=True):

        result = await routes_mod.state_query(
            state_code="claimify",
            request=request,
            http_request=fake_http_request,
            auth=_make_auth(),
        )

    assert result.success is True
    assert result.state_code == "claimify"
    assert result.state_name == "Claimify Providers"


@pytest.mark.asyncio
async def test_state_query_unknown_code_without_org_id_returns_404():
    """Unknown state_code + no org_id → 404 (API-key / unauthenticated)."""
    from fastapi import HTTPException
    import app.api.v2.routes as routes_mod
    from app.models.query_models import StateQueryRequest

    request = StateQueryRequest(query="anything", include_visualization=False, include_analytics=False)
    fake_http_request = MagicMock()
    fake_http_request.state.query_id = "qid-test"

    mock_scm = MagicMock()
    mock_scm.validate_state_code = MagicMock(return_value=False)
    mock_scm.list_codes = MagicMock(return_value=["osun", "fct"])

    with patch.object(routes_mod, "state_config_manager", mock_scm):
        with pytest.raises(HTTPException) as exc_info:
            await routes_mod.state_query(
                state_code="notastate",
                request=request,
                http_request=fake_http_request,
                auth={"user_id": "admin", "auth_method": "api_key", "authenticated": True},
            )

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_state_query_known_state_code_routes_to_state_pipeline():
    """Known state code routes to state pipeline (regression guard — conversational short-circuit)."""
    import app.api.v2.routes as routes_mod
    from app.models.query_models import StateQueryRequest

    request = StateQueryRequest(query="hello", include_visualization=False, include_analytics=False)
    fake_http_request = MagicMock()
    fake_http_request.state.query_id = "qid-test"
    fake_http_request.client.host = "127.0.0.1"
    fake_http_request.headers.get = MagicMock(return_value="pytest")

    mock_state = MagicMock()
    mock_state.code = "osun"
    mock_state.name = "Osun State"

    mock_scm = MagicMock()
    mock_scm.validate_state_code = MagicMock(return_value=True)
    mock_scm.get_state = MagicMock(return_value=mock_state)

    mock_metrics = MagicMock()
    mock_metrics.active_queries.labels.return_value.inc = MagicMock()
    mock_metrics.active_queries.labels.return_value.dec = MagicMock()

    with patch.object(routes_mod, "state_config_manager", mock_scm), \
         patch.object(routes_mod, "metrics", mock_metrics), \
         patch("app.api.v2.routes.detect_conversational", return_value="greeting", create=True), \
         patch("app.core.conversational.detect_conversational", return_value="greeting"), \
         patch("app.core.conversational.get_conversational_response",
               return_value={"summary": "Hello!", "source": "conversational", "confidence": 1.0}):

        result = await routes_mod.state_query(
            state_code="osun",
            request=request,
            http_request=fake_http_request,
            auth={"user_id": "admin", "auth_method": "api_key", "authenticated": True},
        )

    assert result.success is True
    assert result.state_code == "osun"
    assert result.state_name == "Osun State"
