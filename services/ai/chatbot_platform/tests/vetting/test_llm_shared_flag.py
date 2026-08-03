"""
Flag-switch tests for BedrockLLMClient's VETTING_USE_SHARED_LLM_CLIENT migration
(Milestone 10 — see /root/.claude/plans/splendid-conjuring-dream.md).

Same pattern as Milestones 2/6/7's test_*_shared_flag.py files: flag off never
touches shared.llm; flag on delegates to it and preserves the exact same
JSON-parsing/metadata behavior as the native boto3 path.
"""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.vetting.llm import BedrockLLMClient


@pytest.fixture(autouse=True)
def _clean_env():
    """Ensure the flag is unset before and after every test, regardless of
    what the test itself sets — this flag is read directly from os.environ
    (not app.core.config), so nothing else resets it between tests."""
    original = os.environ.pop("VETTING_USE_SHARED_LLM_CLIENT", None)
    yield
    if original is None:
        os.environ.pop("VETTING_USE_SHARED_LLM_CLIENT", None)
    else:
        os.environ["VETTING_USE_SHARED_LLM_CLIENT"] = original


def test_flag_defaults_off():
    client = BedrockLLMClient()
    assert client._use_shared_llm_client() is False


@pytest.mark.parametrize("value", ["true", "True", "1", "yes", "YES"])
def test_flag_recognizes_truthy_values(value):
    os.environ["VETTING_USE_SHARED_LLM_CLIENT"] = value
    client = BedrockLLMClient()
    assert client._use_shared_llm_client() is True


@pytest.mark.parametrize("value", ["false", "0", "no", ""])
def test_flag_recognizes_falsy_values(value):
    os.environ["VETTING_USE_SHARED_LLM_CLIENT"] = value
    client = BedrockLLMClient()
    assert client._use_shared_llm_client() is False


@pytest.mark.asyncio
async def test_flag_off_uses_native_path_not_shared_llm():
    """Flag off (default): _invoke_bedrock must call the native boto3 path,
    never import/construct a SharedLLMClient."""
    client = BedrockLLMClient(timeout_seconds=15)

    with patch.object(
        client, "_invoke_bedrock_native", new_callable=AsyncMock
    ) as mock_native, patch.object(
        client, "_invoke_bedrock_via_shared_client", new_callable=AsyncMock
    ) as mock_shared:
        mock_native.return_value = (
            '{"narrative": "ok", "overall_recommendation": "APPROVE", '
            '"confidence": "HIGH", "key_concerns": []}'
        )

        result = await client._invoke_bedrock("some prompt")

    mock_native.assert_called_once_with("some prompt")
    mock_shared.assert_not_called()
    assert result["overall_recommendation"] == "APPROVE"
    assert result["generated_by"] == "claude-sonnet-4-5 via bedrock"


@pytest.mark.asyncio
async def test_flag_on_uses_shared_client_not_native():
    """Flag on: _invoke_bedrock must delegate to the shared.llm path instead
    of ever touching boto3 directly."""
    os.environ["VETTING_USE_SHARED_LLM_CLIENT"] = "true"
    client = BedrockLLMClient(timeout_seconds=15)

    with patch.object(
        client, "_invoke_bedrock_native", new_callable=AsyncMock
    ) as mock_native, patch.object(
        client, "_invoke_bedrock_via_shared_client", new_callable=AsyncMock
    ) as mock_shared:
        mock_shared.return_value = (
            '{"narrative": "ok", "overall_recommendation": "QUERY", '
            '"confidence": "MEDIUM", "key_concerns": ["x"]}'
        )

        result = await client._invoke_bedrock("some prompt")

    mock_shared.assert_called_once_with("some prompt")
    mock_native.assert_not_called()
    assert result["overall_recommendation"] == "QUERY"
    assert result["generated_by"] == "claude-sonnet-4-5 via bedrock"


@pytest.mark.asyncio
async def test_flag_on_shared_client_builds_bedrock_provider_spec():
    """_invoke_bedrock_via_shared_client must construct a SharedLLMClient
    with a single bedrock ProviderSpec matching this client's model/region,
    and call generate() with the same temperature/max_tokens as the native
    path used (0.3 / 1000)."""
    client = BedrockLLMClient(timeout_seconds=15, region="eu-west-1")

    fake_shared_client = MagicMock()
    fake_shared_client.generate = AsyncMock(return_value="raw text")

    with patch(
        "shared.llm.SharedLLMClient", return_value=fake_shared_client
    ) as mock_client_cls:
        result = await client._invoke_bedrock_via_shared_client("some prompt")

    assert result == "raw text"
    mock_client_cls.assert_called_once()
    _, kwargs = mock_client_cls.call_args
    providers = kwargs["providers"]
    assert len(providers) == 1
    assert providers[0].kind == "bedrock"
    assert providers[0].model == client.model_id
    assert providers[0].region == "eu-west-1"
    fake_shared_client.generate.assert_called_once_with(
        "some prompt", temperature=0.3, max_tokens=1000
    )


@pytest.mark.asyncio
async def test_flag_on_still_parses_code_fenced_json_same_as_native():
    """Regression guard: the JSON-parsing/fence-stripping logic in
    _invoke_bedrock is shared by both paths and must behave identically
    regardless of which text-generation path produced the raw text."""
    os.environ["VETTING_USE_SHARED_LLM_CLIENT"] = "true"
    client = BedrockLLMClient(timeout_seconds=15)

    with patch.object(
        client, "_invoke_bedrock_via_shared_client", new_callable=AsyncMock
    ) as mock_shared:
        mock_shared.return_value = (
            '```json\n{"narrative": "ok", "overall_recommendation": "REJECT", '
            '"confidence": "LOW", "key_concerns": []}\n```'
        )

        result = await client._invoke_bedrock("some prompt")

    assert result["overall_recommendation"] == "REJECT"
    assert result["confidence"] == "LOW"
