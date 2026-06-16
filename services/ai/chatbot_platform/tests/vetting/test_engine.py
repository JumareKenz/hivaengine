"""
Integration tests for vetting engine.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from app.services.vetting.engine import VettingEngine


@pytest.mark.asyncio
async def test_vetting_engine_complete_flow(
    mock_claim,
    mock_service_lines,
    mock_enrollee,
    mock_plan,
    mock_tariffs,
    mock_drugs,
):
    """Test complete vetting workflow."""
    engine = VettingEngine()

    # Mock data loader
    mock_data = {
        "claim": mock_claim,
        "service_lines": mock_service_lines,
        "enrollee": mock_enrollee,
        "plan": mock_plan,
        "tariffs": mock_tariffs,
        "drugs": mock_drugs,
    }

    with patch.object(engine.data_loader, "load_claim_data", new_callable=AsyncMock) as mock_load:
        mock_load.return_value = mock_data

        # Mock LLM client
        with patch.object(engine, "llm_client", new=MagicMock()):
            engine.llm_client.generate_recommendation = AsyncMock(
                return_value={
                    "narrative": "Test narrative",
                    "overall_recommendation": "QUERY",
                    "confidence": "MEDIUM",
                    "key_concerns": ["Price variance"],
                    "generated_by": "mock",
                }
            )

            # Mock connection
            mock_connection = MagicMock()

            result = await engine.vet_claim(
                claim_id="CLM-2026-12345",
                org_id=UUID("12345678-1234-1234-1234-123456789012"),
                connection=mock_connection,
                options={"checks": ["price", "eligibility"], "include_ai_recommendation": True},
            )

    # Verify response structure
    assert result["claim_id"] == "CLM-2026-12345"
    assert result["vetting_status"] in ["PASS", "QUERY", "REJECT"]
    assert isinstance(result["checks"], list)
    assert len(result["checks"]) > 0
    assert "claim_summary" in result
    assert "ai_recommendation" in result
    assert "metadata" in result
    assert result["metadata"]["vetting_id"]
    assert result["metadata"]["duration_ms"] >= 0


@pytest.mark.asyncio
async def test_vetting_engine_price_check_only(
    mock_claim,
    mock_service_lines,
    mock_enrollee,
    mock_plan,
    mock_tariffs,
    mock_drugs,
):
    """Test vetting with only price check enabled."""
    engine = VettingEngine()

    mock_data = {
        "claim": mock_claim,
        "service_lines": mock_service_lines,
        "enrollee": mock_enrollee,
        "plan": mock_plan,
        "tariffs": mock_tariffs,
        "drugs": mock_drugs,
    }

    with patch.object(engine.data_loader, "load_claim_data", new_callable=AsyncMock) as mock_load:
        mock_load.return_value = mock_data

        mock_connection = MagicMock()

        result = await engine.vet_claim(
            claim_id="CLM-2026-12345",
            org_id=UUID("12345678-1234-1234-1234-123456789012"),
            connection=mock_connection,
            options={"checks": ["price"], "include_ai_recommendation": False},
        )

    # Should only have price check results
    assert result["ai_recommendation"] is None
    assert result["metadata"]["checks_run"] == ["price"]


@pytest.mark.asyncio
async def test_vetting_engine_handles_missing_data(mock_claim):
    """Test engine handles missing enrollee/plan gracefully."""
    engine = VettingEngine()

    mock_data = {
        "claim": mock_claim,
        "service_lines": [],
        "enrollee": None,
        "plan": None,
        "tariffs": {},
        "drugs": {},
    }

    with patch.object(engine.data_loader, "load_claim_data", new_callable=AsyncMock) as mock_load:
        mock_load.return_value = mock_data

        mock_connection = MagicMock()

        result = await engine.vet_claim(
            claim_id="CLM-2026-12345",
            org_id=UUID("12345678-1234-1234-1234-123456789012"),
            connection=mock_connection,
            options={"include_ai_recommendation": False},
        )

    # Should complete without crashing
    assert result["claim_id"] == "CLM-2026-12345"
    assert result["vetting_status"] in ["PASS", "QUERY", "REJECT"]
