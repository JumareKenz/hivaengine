"""
Unit tests for InsightsEngine.

Run:
  cd services/ai/admin_chat
  pytest tests/agency/test_insights_engine.py -v
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_conn_row(db_type: str = "mysql") -> dict:
    return {
        "id": "conn-222",
        "org_id": "org-bbb",
        "db_type": db_type,
        "host_encrypted": "ENC",
        "encrypted_password": "ENC",
        "encryption_key_id": "key-2",
        "status": "active",
    }


def _monthly_rows():
    return [{"total_claims": 800, "approved": 640, "rejected": 160, "approval_rate_pct": 80.0, "total_disbursed": 12000000}]


def _diagnoses_rows():
    return [
        {"diagnosis_code": "J06", "diagnosis_name": "URTI", "frequency": 250},
        {"diagnosis_code": "A09", "diagnosis_name": "Diarrhoea", "frequency": 180},
        {"diagnosis_code": "K29", "diagnosis_name": "Gastritis", "frequency": 95},
    ]


def _trend_rows():
    return [
        {"month": "2025-03", "claims_count": 600, "total_amount": 9000000},
        {"month": "2025-04", "claims_count": 750, "total_amount": 11000000},
    ]


def _facility_rows():
    return [
        {"facility_name": "Lagos GH", "facility_code": "LGH01", "total_claims": 300, "approved": 270, "approval_rate_pct": 90.0, "total_disbursed": 5000000},
        {"facility_name": "Kano CH", "facility_code": "KCH01", "total_claims": 200, "approved": 160, "approval_rate_pct": 80.0, "total_disbursed": 3200000},
    ]


def _anomaly_rows():
    return [
        {"id": "cl-999", "facility_name": "X Clinic", "diagnosis_code": "Z99", "amount": 750000, "created_at": "2026-02-01", "status": "approved"},
    ]


@pytest.fixture
def repo_with_primary(monkeypatch):
    conn_row = _make_conn_row()
    repo_mock = MagicMock()
    repo_mock.get_by_id = AsyncMock(return_value=conn_row)
    repo_mock.get_primary = AsyncMock(return_value=conn_row)
    audit_mock = MagicMock()
    audit_mock.log = AsyncMock(return_value="audit-insight-1")

    monkeypatch.setattr(
        "app.services.insights_engine.OrgConnectionRepository",
        lambda pool: repo_mock,
    )
    monkeypatch.setattr(
        "app.services.insights_engine.QueryAuditRepository",
        lambda pool: audit_mock,
    )
    return repo_mock, audit_mock


@pytest.fixture
def groq_narrative(monkeypatch):
    """Patch groq to return a canned narrative."""
    async def _gen(*args, **kwargs):
        return "This is a synthetic narrative about healthcare analytics."
    monkeypatch.setattr("app.services.insights_engine.groq_client.generate", _gen)


def _patch_exec(monkeypatch, rows):
    """Patch _execute_via_manager to return *rows*."""
    async def _exec(self, sql, conn_row, org_id, db_type):
        return rows, None
    from app.services.insights_engine import InsightsEngine
    monkeypatch.setattr(InsightsEngine, "_execute_via_manager", _exec)


def _make_engine(platform_pool=None):
    from app.services.insights_engine import InsightsEngine
    return InsightsEngine(
        platform_pool=platform_pool or MagicMock(),
        connection_manager=MagicMock(),
        crypto=MagicMock(),
    )


# ── Tests: all five insight types ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_monthly_summary(repo_with_primary, groq_narrative, monkeypatch):
    _patch_exec(monkeypatch, _monthly_rows())
    engine = _make_engine()
    result = await engine.generate(
        insight_type="monthly_summary",
        org_id="org-bbb",
        user_id="u-1",
        connection_id="conn-222",
    )
    assert "error" not in result or result.get("error") is None
    assert result["insight_type"] == "monthly_summary"
    km = result["key_metrics"]
    assert km["total_claims"] == 800
    assert km["approval_rate_pct"] == 80.0
    assert result["narrative"] is not None


@pytest.mark.asyncio
async def test_top_diagnoses(repo_with_primary, groq_narrative, monkeypatch):
    _patch_exec(monkeypatch, _diagnoses_rows())
    engine = _make_engine()
    result = await engine.generate(
        insight_type="top_diagnoses",
        org_id="org-bbb",
        user_id="u-1",
    )
    assert result["insight_type"] == "top_diagnoses"
    km = result["key_metrics"]
    assert km["total_distinct_codes"] == 3
    assert km["top_diagnoses"][0]["code"] == "J06"


@pytest.mark.asyncio
async def test_claims_trend(repo_with_primary, groq_narrative, monkeypatch):
    _patch_exec(monkeypatch, _trend_rows())
    engine = _make_engine()
    result = await engine.generate(
        insight_type="claims_trend",
        org_id="org-bbb",
        user_id="u-1",
    )
    assert result["insight_type"] == "claims_trend"
    km = result["key_metrics"]
    assert km["months_covered"] == 2
    assert km["total_claims"] == 1350


@pytest.mark.asyncio
async def test_facility_performance(repo_with_primary, groq_narrative, monkeypatch):
    _patch_exec(monkeypatch, _facility_rows())
    engine = _make_engine()
    result = await engine.generate(
        insight_type="facility_performance",
        org_id="org-bbb",
        user_id="u-1",
    )
    km = result["key_metrics"]
    assert km["total_facilities"] == 2
    assert km["top_performers"][0]["name"] == "Lagos GH"


@pytest.mark.asyncio
async def test_anomaly_detection(repo_with_primary, groq_narrative, monkeypatch):
    _patch_exec(monkeypatch, _anomaly_rows())
    engine = _make_engine()
    result = await engine.generate(
        insight_type="anomaly_detection",
        org_id="org-bbb",
        user_id="u-1",
    )
    km = result["key_metrics"]
    assert km["anomalous_claims"] == 1
    assert km["highest_amount"] == 750000


# ── Tests: legacy fallback ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_legacy_fallback_no_platform_pool(groq_narrative, monkeypatch):
    """When platform_pool is None and connection_id is None, falls back to legacy."""
    legacy_rows = [{"total_claims": 100, "approved": 80, "rejected": 20, "approval_rate_pct": 80.0, "total_disbursed": 500000}]

    async def _legacy_exec(self, sql):
        return legacy_rows, None

    from app.services.insights_engine import InsightsEngine
    monkeypatch.setattr(InsightsEngine, "_execute_legacy", _legacy_exec)

    engine = InsightsEngine(
        platform_pool=None,
        connection_manager=None,
        crypto=None,
    )
    result = await engine.generate(
        insight_type="monthly_summary",
        org_id="org-legacy",
        user_id="u-legacy",
    )
    # Should still produce a result (from legacy path)
    assert result["insight_type"] == "monthly_summary"
    assert result.get("narrative") is not None or result.get("key_metrics") is not None


# ── Tests: invalid insight type ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_invalid_insight_type():
    engine = _make_engine()
    result = await engine.generate(
        insight_type="does_not_exist",
        org_id="org-x",
        user_id="u-x",
    )
    assert "error" in result
    assert "Unknown" in result["error"]


# ── Tests: audit log called ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_audit_log_called(repo_with_primary, groq_narrative, monkeypatch):
    """Verify audit.log is called even on success."""
    _patch_exec(monkeypatch, _monthly_rows())
    _, audit_mock = repo_with_primary

    engine = _make_engine()
    await engine.generate(
        insight_type="monthly_summary",
        org_id="org-bbb",
        user_id="u-1",
        connection_id="conn-222",
    )
    audit_mock.log.assert_called_once()
    call_kwargs = audit_mock.log.call_args.kwargs
    assert "insight:monthly_summary" in call_kwargs["nl_query"]


# ── Tests: narration PII redaction ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_narration_pii_redacted(repo_with_primary, monkeypatch):
    """Narrative containing a phone number gets redacted."""
    async def _gen(*args, **kwargs):
        return "Contact 08012345678 for more info. admin@health.ng is the contact."
    monkeypatch.setattr("app.services.insights_engine.groq_client.generate", _gen)
    _patch_exec(monkeypatch, _monthly_rows())

    engine = _make_engine()
    result = await engine.generate(
        insight_type="monthly_summary",
        org_id="org-bbb",
        user_id="u-1",
    )
    narrative = result.get("narrative") or ""
    assert "08012345678" not in narrative
    assert "@" not in narrative


# ── Tests: key_metrics extractor ─────────────────────────────────────────────

def test_extract_key_metrics_monthly():
    from app.services.insights_engine import _extract_key_metrics
    rows = [{"total_claims": 500, "approved": 400, "rejected": 100, "approval_rate_pct": 80.0, "total_disbursed": 8000000}]
    km = _extract_key_metrics("monthly_summary", rows)
    assert km["total_claims"] == 500
    assert km["approval_rate_pct"] == 80.0


def test_extract_key_metrics_trend():
    from app.services.insights_engine import _extract_key_metrics
    rows = [
        {"month": "2026-01", "claims_count": 300, "total_amount": 5000000},
        {"month": "2026-02", "claims_count": 350, "total_amount": 6000000},
    ]
    km = _extract_key_metrics("claims_trend", rows)
    assert km["total_claims"] == 650
    assert km["months_covered"] == 2


def test_extract_key_metrics_empty():
    from app.services.insights_engine import _extract_key_metrics
    km = _extract_key_metrics("monthly_summary", [])
    assert km == {}
