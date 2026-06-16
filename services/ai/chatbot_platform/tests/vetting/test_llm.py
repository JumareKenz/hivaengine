"""
Unit tests for LLM integration.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.vetting.llm import BedrockLLMClient


@pytest.mark.asyncio
async def test_llm_generate_recommendation_success(mock_bedrock_response):
    """LLM successfully generates recommendation."""
    client = BedrockLLMClient(timeout_seconds=15)

    claim_summary = {
        "claim_id": "CLM-001",
        "enrollee_id": "ENR-001",
        "facility": "General Hospital",
        "total_submitted_amount": 45000,
        "total_recommended_amount": 42000,
        "service_line_count": 2,
    }

    check_results = [
        {
            "check_name": "price_comparison",
            "status": "QUERY",
            "remark_text": "Price exceeds tariff by 25%",
        }
    ]

    with patch.object(client, "_get_client") as mock_get_client:
        mock_boto_client = MagicMock()
        mock_boto_client.converse.return_value = mock_bedrock_response
        mock_get_client.return_value = mock_boto_client

        result = await client.generate_recommendation(claim_summary, check_results)

    assert result["overall_recommendation"] in ["APPROVE", "QUERY", "REJECT"]
    assert result["confidence"] in ["HIGH", "MEDIUM", "LOW"]
    assert "generated_by" in result
    assert "claude" in result["generated_by"].lower()


@pytest.mark.asyncio
async def test_llm_fallback_on_timeout():
    """LLM timeout triggers rule-based fallback."""
    client = BedrockLLMClient(timeout_seconds=0.1)

    claim_summary = {"claim_id": "CLM-001"}
    check_results = [
        {"check_name": "price_comparison", "status": "FAIL", "remark_text": "Critical issue"}
    ]

    with patch.object(client, "_invoke_bedrock", new_callable=AsyncMock) as mock_invoke:
        # Simulate slow response
        async def slow_response(_):
            import asyncio
            await asyncio.sleep(1)
            return {}

        mock_invoke.side_effect = slow_response

        result = await client.generate_recommendation(claim_summary, check_results)

    assert result["generated_by"] == "rule-based fallback (timeout)"
    assert result["overall_recommendation"] == "REJECT"


def test_fallback_response_logic():
    """Rule-based fallback produces correct recommendations."""
    client = BedrockLLMClient()

    # Test APPROVE case
    check_results = [
        {"check_name": "price_comparison", "status": "PASS", "remark_text": "OK"},
        {"check_name": "eligibility_check", "status": "PASS", "remark_text": "OK"},
    ]
    result = client._fallback_response(check_results, reason="test")
    assert result["overall_recommendation"] == "APPROVE"
    assert result["confidence"] == "HIGH"

    # Test REJECT case
    check_results = [
        {"check_name": "price_comparison", "status": "FAIL", "remark_text": "Too high"},
        {"check_name": "eligibility_check", "status": "FAIL", "remark_text": "Not eligible"},
    ]
    result = client._fallback_response(check_results, reason="test")
    assert result["overall_recommendation"] == "REJECT"
    assert result["confidence"] in ["HIGH", "MEDIUM"]

    # Test QUERY case
    check_results = [
        {"check_name": "price_comparison", "status": "QUERY", "remark_text": "Needs review"},
    ]
    result = client._fallback_response(check_results, reason="test")
    assert result["overall_recommendation"] == "QUERY"
    assert result["confidence"] == "MEDIUM"
