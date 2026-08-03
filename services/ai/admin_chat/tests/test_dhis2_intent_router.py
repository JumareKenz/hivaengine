"""
Characterization tests for app/services/dhis2_intent_router.py — zero test
coverage before this milestone (Milestone 11, see
/root/.claude/plans/splendid-conjuring-dream.md).
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.dhis2_intent_router import (
    DHIS2IntentClassifier,
    handle_data_quality_check_intent,
    handle_data_validation_intent,
    handle_report_generation_intent,
)


# ── _classify_with_regex: priority order ─────────────────────────────────────


@pytest.fixture
def classifier():
    return DHIS2IntentClassifier()


def test_regex_validation_takes_priority(classifier):
    assert classifier._classify_with_regex("please validate data for Q1") == "data_validation"


def test_regex_quality_over_report_and_query(classifier):
    assert classifier._classify_with_regex("find outliers and generate report for it") == "data_quality_check"


def test_regex_report_over_query(classifier):
    assert classifier._classify_with_regex("generate report and query indicators") == "report_generation"


def test_regex_query_matches(classifier):
    assert classifier._classify_with_regex("show me data for malaria") == "data_query"


def test_regex_no_pattern_matches_falls_to_general(classifier):
    assert classifier._classify_with_regex("hello there") == "general_conversation"


# ── classify_intent: LLM path + regex fallback ───────────────────────────────


@pytest.mark.asyncio
async def test_classify_intent_uses_llm_result(classifier):
    with patch(
        "app.services.dhis2_intent_router.OpenRouterClient"
    ) as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value=json.dumps({"intent": "report_generation"}))
        mock_cls.return_value = mock_client

        result = await classifier.classify_intent("make me a PDF of this")

    assert result == "report_generation"


@pytest.mark.asyncio
async def test_classify_intent_falls_back_to_regex_on_llm_exception(classifier):
    with patch("app.services.dhis2_intent_router.OpenRouterClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(side_effect=RuntimeError("provider down"))
        mock_cls.return_value = mock_client

        result = await classifier.classify_intent("validate this data")

    assert result == "data_validation"


@pytest.mark.asyncio
async def test_classify_intent_falls_back_to_regex_on_invalid_llm_json(classifier):
    with patch("app.services.dhis2_intent_router.OpenRouterClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value="not json at all")
        mock_cls.return_value = mock_client

        result = await classifier.classify_intent("check completeness")

    assert result == "data_validation"


@pytest.mark.asyncio
async def test_classify_intent_falls_back_to_regex_on_unrecognized_llm_intent(classifier):
    """LLM returns syntactically valid JSON but an intent outside the allowed set."""
    with patch("app.services.dhis2_intent_router.OpenRouterClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value=json.dumps({"intent": "not_a_real_intent"}))
        mock_cls.return_value = mock_client

        result = await classifier.classify_intent("show me data")

    assert result == "data_query"


# ── handle_data_validation_intent ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_data_validation_missing_context_returns_error():
    result = await handle_data_validation_intent(
        "validate please", context={}, connection_id="c1", org_id="o1"
    )
    assert result["success"] is False
    assert "Please specify" in result["error"]


@pytest.mark.asyncio
async def test_data_validation_success_computes_completeness():
    context = {
        "selectedOrgUnits": ["OU1"],
        "selectedPeriods": ["2026Q1"],
        "selectedDataElements": ["DE1", "DE2"],
    }
    fake_analytics = MagicMock()
    fake_analytics.query_analytics = AsyncMock(
        return_value={"success": True, "rows": [["r1"]]}  # 1 of 2 expected combos present
    )
    fake_analytics.close = AsyncMock()

    with patch(
        "app.services.dhis2_analytics.Dhis2AnalyticsQuery", return_value=fake_analytics
    ), patch("app.services.dhis2_intent_router.OpenRouterClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value="Summary text")
        mock_cls.return_value = mock_client

        result = await handle_data_validation_intent(
            "validate Q1 data", context=context, connection_id="c1", org_id="o1"
        )

    assert result["success"] is True
    assert result["completeness_rate"] == 50.0
    assert len(result["issues"]) == 1
    assert result["issues"][0]["issue_type"] == "missing"
    fake_analytics.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_data_validation_analytics_failure_propagates_error():
    context = {"selectedOrgUnits": ["OU1"], "selectedPeriods": ["2026Q1"], "selectedDataElements": ["DE1"]}
    fake_analytics = MagicMock()
    fake_analytics.query_analytics = AsyncMock(return_value={"success": False, "error": "auth failed"})
    fake_analytics.close = AsyncMock()

    with patch("app.services.dhis2_analytics.Dhis2AnalyticsQuery", return_value=fake_analytics):
        result = await handle_data_validation_intent(
            "validate", context=context, connection_id="c1", org_id="o1"
        )

    assert result["success"] is False
    assert "auth failed" in result["error"]
    fake_analytics.close.assert_awaited_once()


# ── handle_data_quality_check_intent ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_data_quality_missing_context_returns_error():
    result = await handle_data_quality_check_intent(
        "check quality", context={}, connection_id="c1", org_id="o1"
    )
    assert result["success"] is False


@pytest.mark.asyncio
async def test_data_quality_fewer_than_two_periods_returns_fallback():
    context = {"selectedOrgUnits": ["OU1"], "selectedPeriods": ["2026Q1"], "selectedDataElements": ["DE1"]}
    result = await handle_data_quality_check_intent(
        "check quality", context=context, connection_id="c1", org_id="o1"
    )
    assert result["success"] is True
    assert result["overall_score"] is None
    assert result["outliers"] == []


@pytest.mark.asyncio
async def test_data_quality_with_period_range_computes_score():
    context = {
        "selectedOrgUnits": ["OU1"],
        "selectedPeriods": ["202601", "202606"],
        "selectedDataElements": ["DE1"],
    }
    fake_analytics = MagicMock()
    fake_analytics.detect_outliers = AsyncMock(
        return_value={"success": True, "outlierValues": [{"de": "DE1"}, {"de": "DE1"}]}
    )
    fake_analytics.close = AsyncMock()

    with patch(
        "app.services.dhis2_analytics.Dhis2AnalyticsQuery", return_value=fake_analytics
    ), patch("app.services.dhis2_intent_router.OpenRouterClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value="Quality summary")
        mock_cls.return_value = mock_client

        result = await handle_data_quality_check_intent(
            "check quality for last 6 months", context=context, connection_id="c1", org_id="o1"
        )

    assert result["success"] is True
    assert result["overall_score"] == 90  # max(0, 100 - 2*5)
    assert len(result["outliers"]) == 2


@pytest.mark.asyncio
async def test_data_quality_degenerate_periods_produce_malformed_dates_not_the_2024_fallback():
    """
    Documents an actual-behavior finding (see Milestone 11 in
    /root/.claude/plans/splendid-conjuring-dream.md): the code comments this
    date-conversion block as "simplified" with a hardcoded 2024-01-01/
    2024-12-31 except-branch fallback for malformed periods. Verified here
    that the fallback is effectively unreachable for string inputs — Python
    string slicing never raises, even on empty strings — so degenerate
    periods instead silently produce malformed date strings ("-01-01") that
    get sent straight to DHIS2's outlier-detection API, rather than hitting
    either a clean error or the documented fallback. Left as a disclosed gap,
    not fixed: the right behavior (reject invalid periods vs. use a smarter
    default) is a product decision, not a mechanical fix.
    """
    context = {
        "selectedOrgUnits": ["OU1"],
        "selectedPeriods": ["", ""],  # empty strings: slicing doesn't raise in Python, so the
        # except-branch (hardcoded 2024-01-01/2024-12-31) never actually fires here either —
        # see the assertion below for what really happens.
        "selectedDataElements": ["DE1"],
    }
    fake_analytics = MagicMock()
    fake_analytics.detect_outliers = AsyncMock(return_value={"success": True, "outlierValues": []})
    fake_analytics.close = AsyncMock()

    with patch(
        "app.services.dhis2_analytics.Dhis2AnalyticsQuery", return_value=fake_analytics
    ), patch("app.services.dhis2_intent_router.OpenRouterClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.generate = AsyncMock(return_value="Quality summary")
        mock_cls.return_value = mock_client

        await handle_data_quality_check_intent(
            "check quality", context=context, connection_id="c1", org_id="o1"
        )

    call_kwargs = fake_analytics.detect_outliers.call_args.kwargs
    # Empty-string period slicing doesn't actually raise in Python (slicing out of
    # range just yields ""), so this documents the *actual* current behavior rather
    # than asserting the except-branch fired: start_date/end_date end up malformed
    # ("-01-01"/"-12-31") rather than a clean fallback. This is exactly the kind of
    # silent-wrongness the disclosed gap describes.
    assert call_kwargs["start_date"] == "-01-01"
    assert call_kwargs["end_date"] == "-12-31"


# ── handle_report_generation_intent ──────────────────────────────────────────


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


@pytest.mark.asyncio
async def test_report_generation_missing_fields_returns_error():
    result = await handle_report_generation_intent(
        "generate a report", context={}, connection_id="c1", org_id="o1", user_id="u1"
    )
    assert result["success"] is False
    assert "Please select" in result["message"]


@pytest.mark.asyncio
async def test_report_generation_success_returns_download_url():
    context = {
        "selectedOrgUnits": ["OU1"],
        "selectedPeriods": ["2026Q1"],
        "selectedIndicators": ["IND1"],
        "selectedDataElements": [],
    }
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetchrow = AsyncMock(
        return_value={"status": "success", "output_file_url": "https://example.com/r.pdf", "error_message": None}
    )
    pool = _fake_pool(conn)

    with patch("app.core.platform_db.get_platform_db", return_value=pool), patch(
        "app.services.report_scheduler.execute_report_job", new=AsyncMock()
    ):
        result = await handle_report_generation_intent(
            "generate a report", context=context, connection_id="c1", org_id="o1", user_id="u1"
        )

    assert result["success"] is True
    assert result["download_url"] == "https://example.com/r.pdf"


@pytest.mark.asyncio
async def test_report_generation_job_failure_returns_error_message():
    context = {
        "selectedOrgUnits": ["OU1"],
        "selectedPeriods": ["2026Q1"],
        "selectedIndicators": ["IND1"],
        "selectedDataElements": [],
    }
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetchrow = AsyncMock(
        return_value={"status": "failed", "output_file_url": None, "error_message": "DHIS2 timeout"}
    )
    pool = _fake_pool(conn)

    with patch("app.core.platform_db.get_platform_db", return_value=pool), patch(
        "app.services.report_scheduler.execute_report_job", new=AsyncMock()
    ):
        result = await handle_report_generation_intent(
            "generate a report", context=context, connection_id="c1", org_id="o1", user_id="u1"
        )

    assert result["success"] is False
    assert "DHIS2 timeout" in result["message"]


@pytest.mark.asyncio
async def test_report_generation_execute_raises_returns_error_message():
    context = {
        "selectedOrgUnits": ["OU1"],
        "selectedPeriods": ["2026Q1"],
        "selectedIndicators": ["IND1"],
        "selectedDataElements": [],
    }
    conn = MagicMock()
    conn.execute = AsyncMock()
    pool = _fake_pool(conn)

    with patch("app.core.platform_db.get_platform_db", return_value=pool), patch(
        "app.services.report_scheduler.execute_report_job", new=AsyncMock(side_effect=RuntimeError("boom"))
    ):
        result = await handle_report_generation_intent(
            "generate a report", context=context, connection_id="c1", org_id="o1", user_id="u1"
        )

    assert result["success"] is False
    assert "boom" in result["message"]
