"""
Characterization tests for Dhis2MetadataCache (app/services/dhis2_metadata_cache.py)
— zero test coverage before this milestone (Milestone 11, see
/root/.claude/plans/splendid-conjuring-dream.md).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.dhis2_metadata_cache import Dhis2MetadataCache


class _FakeAcquireCtx:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *args):
        return False


def _fake_pool(conn):
    pool = MagicMock()
    pool.acquire.return_value = _FakeAcquireCtx(conn)
    return pool


def _mock_response(json_data):
    resp = MagicMock()
    resp.json.return_value = json_data
    resp.raise_for_status = MagicMock()
    return resp


@pytest.fixture
def cache():
    return Dhis2MetadataCache()


# ── fetch_and_cache_metadata ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fetch_and_cache_metadata_db_unavailable_short_circuits(cache):
    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=False):
        result = await cache.fetch_and_cache_metadata("https://dhis2.example.org", "u", "p", "c1")
    assert result == {"success": False, "error": "Platform DB not available"}


@pytest.mark.asyncio
async def test_fetch_and_cache_metadata_success_aggregates_counts(cache):
    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch.object(cache, "_fetch_indicators", new=AsyncMock(return_value=5)), \
         patch.object(cache, "_fetch_data_elements", new=AsyncMock(return_value=3)), \
         patch.object(cache, "_fetch_org_units", new=AsyncMock(return_value=10)):
        result = await cache.fetch_and_cache_metadata("https://dhis2.example.org", "u", "p", "c1")

    assert result == {"success": True, "indicators": 5, "data_elements": 3, "org_units": 10, "errors": []}


@pytest.mark.asyncio
async def test_fetch_and_cache_metadata_partial_failure_marks_unsuccessful_but_keeps_other_counts(cache):
    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch.object(cache, "_fetch_indicators", new=AsyncMock(side_effect=RuntimeError("boom"))), \
         patch.object(cache, "_fetch_data_elements", new=AsyncMock(return_value=3)), \
         patch.object(cache, "_fetch_org_units", new=AsyncMock(return_value=10)):
        result = await cache.fetch_and_cache_metadata("https://dhis2.example.org", "u", "p", "c1")

    assert result["success"] is False
    assert result["indicators"] == 0
    assert result["data_elements"] == 3
    assert result["org_units"] == 10
    assert len(result["errors"]) == 1


# ── _fetch_indicators: pagination + DB writes ────────────────────────────────


@pytest.mark.asyncio
async def test_fetch_indicators_paginates_until_empty_page(cache):
    conn = MagicMock()
    conn.execute = AsyncMock()
    pool = _fake_pool(conn)

    client = MagicMock()
    client.get = AsyncMock(side_effect=[
        _mock_response({"indicators": [{"id": "I1", "displayName": "Ind 1"}]}),
        _mock_response({"indicators": [{"id": "I2", "displayName": "Ind 2"}]}),
        _mock_response({"indicators": []}),  # terminates the loop
    ])

    with patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        count = await cache._fetch_indicators(client, "https://dhis2.example.org", ("u", "p"), "c1")

    assert count == 2
    assert client.get.await_count == 3
    # 1 DELETE + 2 INSERTs
    assert conn.execute.await_count == 3


# ── get_indicators / get_data_elements: search behavior ──────────────────────


@pytest.mark.asyncio
async def test_get_indicators_db_unavailable_returns_empty_list(cache):
    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=False):
        result = await cache.get_indicators("c1", search="malaria")
    assert result == []


@pytest.mark.asyncio
async def test_get_indicators_no_search_queries_all(cache):
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[{"uid": "I1", "display_name": "Indicator 1"}])
    pool = _fake_pool(conn)

    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        result = await cache.get_indicators("c1")

    assert result == [{"uid": "I1", "display_name": "Indicator 1"}]
    query = conn.fetch.call_args.args[0]
    assert "WHERE connection_id = $1" in query
    assert "ILIKE" not in query


@pytest.mark.asyncio
async def test_get_indicators_single_word_search_uses_ilike(cache):
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    pool = _fake_pool(conn)

    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        await cache.get_indicators("c1", search="malaria")

    args = conn.fetch.call_args.args
    assert "ILIKE" in args[0]
    assert args[2] == "%malaria%"


@pytest.mark.asyncio
async def test_get_indicators_multi_word_search_ands_each_word(cache):
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    pool = _fake_pool(conn)

    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        await cache.get_indicators("c1", search="anc first visit")

    args = conn.fetch.call_args.args
    query = args[0]
    assert query.count("ILIKE") == 3
    assert args[1] == "c1"
    assert "%anc%" in args
    assert "%first%" in args
    assert "%visit%" in args


@pytest.mark.asyncio
async def test_get_data_elements_multi_word_search_limits_to_five_words(cache):
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    pool = _fake_pool(conn)

    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        await cache.get_data_elements("c1", search="one two three four five six seven")

    query = conn.fetch.call_args.args[0]
    assert query.count("ILIKE") == 5


# ── get_org_units / get_org_unit_by_uid ──────────────────────────────────────


@pytest.mark.asyncio
async def test_get_org_units_search_orders_by_level_then_name(cache):
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[{"uid": "OU1"}])
    pool = _fake_pool(conn)

    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        result = await cache.get_org_units("c1", search="Kaduna")

    assert result == [{"uid": "OU1"}]
    assert "ORDER BY level, display_name" in conn.fetch.call_args.args[0]


@pytest.mark.asyncio
async def test_get_org_unit_by_uid_returns_matching_row(cache):
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[{"uid": "OU1", "display_name": "Kaduna State"}])
    pool = _fake_pool(conn)

    with patch("app.services.dhis2_metadata_cache.is_platform_db_available", return_value=True), \
         patch("app.services.dhis2_metadata_cache.get_platform_db", return_value=pool):
        result = await cache.get_org_unit_by_uid("c1", "OU1")

    assert result == [{"uid": "OU1", "display_name": "Kaduna State"}]


# ── search_* aliases ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_search_aliases_delegate_to_get_methods(cache):
    with patch.object(cache, "get_org_units", new=AsyncMock(return_value=["ou"])) as m_ou:
        result = await cache.search_org_units("c1", "term", limit=5)
    assert result == ["ou"]
    m_ou.assert_awaited_once_with("c1", "term", 5)

    with patch.object(cache, "get_indicators", new=AsyncMock(return_value=["ind"])) as m_ind:
        result = await cache.search_indicators("c1", "term", limit=5)
    assert result == ["ind"]
    m_ind.assert_awaited_once_with("c1", "term", 5)

    with patch.object(cache, "get_data_elements", new=AsyncMock(return_value=["de"])) as m_de:
        result = await cache.search_data_elements("c1", "term", limit=5)
    assert result == ["de"]
    m_de.assert_awaited_once_with("c1", "term", 5)
