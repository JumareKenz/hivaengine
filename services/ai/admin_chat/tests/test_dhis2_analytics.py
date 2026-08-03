"""
Characterization tests for Dhis2AnalyticsQuery (app/services/dhis2_analytics.py).

This file had zero test coverage before this milestone (Milestone 11, see
/root/.claude/plans/splendid-conjuring-dream.md). Tests exercise the real
current behavior against mocked HTTP responses and a mocked platform DB —
no production code was changed to write these.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.dhis2_analytics import Dhis2AnalyticsQuery, _dhis2_base_url


# ── _dhis2_base_url (pure function) ─────────────────────────────────────────


def test_base_url_strips_api_suffix():
    assert _dhis2_base_url("https://dhis2.example.org/api/analytics.json") == "https://dhis2.example.org"


def test_base_url_strips_trailing_api():
    assert _dhis2_base_url("https://dhis2.example.org/api") == "https://dhis2.example.org"


def test_base_url_with_subpath_before_api():
    assert _dhis2_base_url("https://dhis2.example.org/kaduna/api/indicators") == "https://dhis2.example.org/kaduna"


def test_base_url_with_no_api_path_unchanged():
    assert _dhis2_base_url("https://dhis2.example.org") == "https://dhis2.example.org"


# ── Fixtures ─────────────────────────────────────────────────────────────────


def _mock_response(status_code=200, json_data=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    resp.raise_for_status = MagicMock()
    return resp


@pytest.fixture
def analytics():
    return Dhis2AnalyticsQuery()


@pytest.fixture
def with_creds(analytics):
    """Patch get_connection_credentials so tests don't need a real DB/crypto setup."""
    with patch.object(
        analytics, "get_connection_credentials",
        new=AsyncMock(return_value=("https://dhis2.example.org", "user", "pass")),
    ):
        yield analytics


@pytest.fixture
def fake_client(analytics):
    """Patch _get_client to return a client whose .get/.post are AsyncMocks."""
    client = MagicMock()
    client.get = AsyncMock()
    client.post = AsyncMock()
    with patch.object(analytics, "_get_client", new=AsyncMock(return_value=client)):
        yield client


# ── query_analytics ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_query_analytics_no_connection_returns_error(analytics):
    with patch.object(analytics, "get_connection_credentials", new=AsyncMock(return_value=None)):
        result = await analytics.query_analytics(
            connection_id="c1", org_id="o1", dx=["X"], pe=["LAST_YEAR"], ou=["USER_ORGUNIT"]
        )
    assert result == {"success": False, "error": "Connection not found or not active"}


@pytest.mark.asyncio
async def test_query_analytics_success_builds_dimensions_and_returns_data(with_creds, fake_client):
    fake_client.get.return_value = _mock_response(
        200, {"headers": ["h1"], "rows": [["a", "b"]], "height": 1, "width": 2, "metaData": {"items": {}}}
    )

    result = await with_creds.query_analytics(
        connection_id="c1", org_id="o1", dx=["DX1", "DX2"], pe=["LAST_4_QUARTERS"], ou=["USER_ORGUNIT"],
        skip_meta=False, output_id_scheme="NAME", include_num_den=True,
    )

    assert result["success"] is True
    assert result["headers"] == ["h1"]
    assert result["rows"] == [["a", "b"]]
    assert result["height"] == 1
    assert result["metadata"] == {"items": {}}

    call_kwargs = fake_client.get.call_args.kwargs
    params = call_kwargs["params"]
    assert "dx:DX1;DX2" in params["dimension"]
    assert "pe:LAST_4_QUARTERS" in params["dimension"]
    assert "ou:USER_ORGUNIT" in params["dimension"]
    assert params["outputIdScheme"] == "NAME"
    assert params["includeNumDen"] == "true"
    assert "skipMeta" not in params  # skip_meta=False -> key omitted entirely


@pytest.mark.asyncio
async def test_query_analytics_skip_meta_true_by_default(with_creds, fake_client):
    fake_client.get.return_value = _mock_response(200, {"headers": [], "rows": [], "height": 0, "width": 0})

    await with_creds.query_analytics(connection_id="c1", org_id="o1", dx=["X"], pe=["LAST_YEAR"], ou=["USER_ORGUNIT"])

    params = fake_client.get.call_args.kwargs["params"]
    assert params["skipMeta"] == "true"


@pytest.mark.parametrize(
    "status_code,expected_substr",
    [(401, "Authentication failed"), (403, "Access denied"), (500, "DHIS2 server error")],
)
@pytest.mark.asyncio
async def test_query_analytics_maps_error_status_codes(with_creds, fake_client, status_code, expected_substr):
    fake_client.get.return_value = _mock_response(status_code, {})
    result = await with_creds.query_analytics(connection_id="c1", org_id="o1", dx=["X"], pe=["LAST_YEAR"], ou=["USER_ORGUNIT"])
    assert result["success"] is False
    assert expected_substr in result["error"]


@pytest.mark.asyncio
async def test_query_analytics_409_uses_response_message(with_creds, fake_client):
    fake_client.get.return_value = _mock_response(409, {"message": "Invalid dimension combination"})
    result = await with_creds.query_analytics(connection_id="c1", org_id="o1", dx=["X"], pe=["LAST_YEAR"], ou=["USER_ORGUNIT"])
    assert result == {"success": False, "error": "Invalid dimension combination"}


@pytest.mark.asyncio
async def test_query_analytics_timeout(with_creds, fake_client):
    fake_client.get.side_effect = httpx.TimeoutException("timed out")
    result = await with_creds.query_analytics(connection_id="c1", org_id="o1", dx=["X"], pe=["LAST_YEAR"], ou=["USER_ORGUNIT"])
    assert result["success"] is False
    assert "timed out" in result["error"].lower()


# ── detect_outliers ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_detect_outliers_success(with_creds, fake_client):
    fake_client.post.return_value = _mock_response(200, {"outlierValues": [{"de": "DX1", "value": 999}]})

    result = await with_creds.detect_outliers(
        connection_id="c1", org_id="o1", start_date="2026-01-01", end_date="2026-06-30",
        ou=["OU1"], de=["DE1"], algorithm="Z_SCORE", threshold=2.5, max_results=50,
    )

    assert result == {"success": True, "outlierValues": [{"de": "DX1", "value": 999}]}
    body = fake_client.post.call_args.kwargs["json"]
    assert body["de"] == ["DE1"]
    assert "ds" not in body  # ds not passed -> omitted


@pytest.mark.asyncio
async def test_detect_outliers_no_connection(analytics):
    with patch.object(analytics, "get_connection_credentials", new=AsyncMock(return_value=None)):
        result = await analytics.detect_outliers(
            connection_id="c1", org_id="o1", start_date="2026-01-01", end_date="2026-06-30", ou=["OU1"]
        )
    assert result["success"] is False


# ── get_validation_rules_by_ids ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_validation_rules_by_ids_empty_list_short_circuits(analytics):
    """No HTTP call at all when rule_ids is empty."""
    result = await analytics.get_validation_rules_by_ids(connection_id="c1", org_id="o1", rule_ids=[])
    assert result == {"success": True, "validationRules": {}}


@pytest.mark.asyncio
async def test_get_validation_rules_by_ids_success_keys_by_id(with_creds, fake_client):
    fake_client.get.return_value = _mock_response(
        200, {"validationRules": [{"id": "R1", "name": "Rule 1"}, {"id": "R2", "name": "Rule 2"}]}
    )
    result = await with_creds.get_validation_rules_by_ids(connection_id="c1", org_id="o1", rule_ids=["R1", "R2"])
    assert result["success"] is True
    assert result["validationRules"]["R1"]["name"] == "Rule 1"
    assert result["validationRules"]["R2"]["name"] == "Rule 2"


# ── get_validation_rule_groups ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_validation_rule_groups_success(with_creds, fake_client):
    fake_client.get.return_value = _mock_response(200, {"validationRuleGroups": [{"id": "G1"}]})
    result = await with_creds.get_validation_rule_groups(connection_id="c1", org_id="o1")
    assert result == {"success": True, "validationRuleGroups": [{"id": "G1"}]}


# ── run_validation ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_validation_extracts_violations_from_wrapper(with_creds, fake_client):
    fake_client.post.return_value = _mock_response(
        200, {"validationRuleViolations": [{"period": "2026Q1"}]}
    )
    result = await with_creds.run_validation(
        connection_id="c1", org_id="o1", start_date="2026-01-01", end_date="2026-03-31", ou="OU1"
    )
    assert result == {"success": True, "violations": [{"period": "2026Q1"}]}


@pytest.mark.asyncio
async def test_run_validation_accepts_bare_list_response(with_creds, fake_client):
    """Documented fallback: if DHIS2 responds with a bare list instead of the
    {"validationRuleViolations": [...]} wrapper, it's used directly."""
    fake_client.post.return_value = _mock_response(200, [{"period": "2026Q1"}])
    result = await with_creds.run_validation(
        connection_id="c1", org_id="o1", start_date="2026-01-01", end_date="2026-03-31", ou="OU1"
    )
    assert result == {"success": True, "violations": [{"period": "2026Q1"}]}


@pytest.mark.asyncio
async def test_run_validation_unexpected_format_yields_empty_violations(with_creds, fake_client):
    fake_client.post.return_value = _mock_response(200, "unexpected string response")
    result = await with_creds.run_validation(
        connection_id="c1", org_id="o1", start_date="2026-01-01", end_date="2026-03-31", ou="OU1"
    )
    assert result == {"success": True, "violations": []}


@pytest.mark.asyncio
async def test_run_validation_includes_vrg_only_when_given(with_creds, fake_client):
    fake_client.post.return_value = _mock_response(200, {"validationRuleViolations": []})
    await with_creds.run_validation(
        connection_id="c1", org_id="o1", start_date="2026-01-01", end_date="2026-03-31", ou="OU1", vrg=["G1"]
    )
    assert fake_client.post.call_args.kwargs["json"]["vrg"] == ["G1"]
