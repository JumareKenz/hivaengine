"""
Tests for shared.llm.providers.call_bedrock — written when it was actually
put to use for the first time (Milestone 10, vetting's BedrockLLMClient
migration). It existed since Milestone 1 with zero test coverage; closing
that gap before building on top of it.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from shared.llm.errors import LLMError, LLMRateLimitError
from shared.llm.providers import call_bedrock


def _fake_converse_response(text: str, usage: dict | None = None):
    response = {"output": {"message": {"content": [{"text": text}]}}}
    if usage is not None:
        response["usage"] = usage
    return response


@pytest.mark.asyncio
async def test_call_bedrock_success_returns_text():
    fake_client = MagicMock()
    fake_client.converse.return_value = _fake_converse_response("  hello from claude  ")

    with patch("boto3.client", return_value=fake_client) as mock_boto_client:
        result = await call_bedrock(
            model_id="anthropic.claude-sonnet-4-20250514",
            region="us-east-1",
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.3,
            max_tokens=1000,
        )

    assert result.content == "hello from claude"
    assert result.usage is None  # no "usage" key in this fake response — never fabricated
    mock_boto_client.assert_called_once_with("bedrock-runtime", region_name="us-east-1")


@pytest.mark.asyncio
async def test_call_bedrock_extracts_real_usage_when_present():
    fake_client = MagicMock()
    fake_client.converse.return_value = _fake_converse_response(
        "ok", usage={"inputTokens": 50, "outputTokens": 15, "totalTokens": 65}
    )

    with patch("boto3.client", return_value=fake_client):
        result = await call_bedrock(
            model_id="m", region="us-east-1", messages=[{"role": "user", "content": "hi"}],
            temperature=0.1, max_tokens=200,
        )

    assert result.usage == {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65}


@pytest.mark.asyncio
async def test_call_bedrock_separates_system_and_turn_messages():
    fake_client = MagicMock()
    fake_client.converse.return_value = _fake_converse_response("ok")

    with patch("boto3.client", return_value=fake_client):
        await call_bedrock(
            model_id="m",
            region="us-east-1",
            messages=[
                {"role": "system", "content": "be terse"},
                {"role": "user", "content": "hi"},
            ],
            temperature=0.1,
            max_tokens=200,
        )

    call_kwargs = fake_client.converse.call_args.kwargs
    assert call_kwargs["system"] == [{"text": "be terse"}]
    assert call_kwargs["messages"] == [{"role": "user", "content": [{"text": "hi"}]}]


@pytest.mark.asyncio
async def test_call_bedrock_omits_system_key_when_no_system_message():
    fake_client = MagicMock()
    fake_client.converse.return_value = _fake_converse_response("ok")

    with patch("boto3.client", return_value=fake_client):
        await call_bedrock(
            model_id="m", region="us-east-1", messages=[{"role": "user", "content": "hi"}],
            temperature=0.1, max_tokens=200,
        )

    assert "system" not in fake_client.converse.call_args.kwargs


@pytest.mark.asyncio
async def test_call_bedrock_throttling_raises_rate_limit_error():
    from botocore.exceptions import ClientError

    fake_client = MagicMock()
    fake_client.converse.side_effect = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Converse"
    )

    with patch("boto3.client", return_value=fake_client):
        with pytest.raises(LLMRateLimitError, match="throttled"):
            await call_bedrock(
                model_id="m", region="us-east-1", messages=[{"role": "user", "content": "hi"}],
                temperature=0.1, max_tokens=200,
            )


@pytest.mark.asyncio
async def test_call_bedrock_other_client_error_raises_llm_error():
    from botocore.exceptions import ClientError

    fake_client = MagicMock()
    fake_client.converse.side_effect = ClientError(
        {"Error": {"Code": "ValidationException", "Message": "bad model id"}}, "Converse"
    )

    with patch("boto3.client", return_value=fake_client):
        with pytest.raises(LLMError, match="Bedrock call failed"):
            await call_bedrock(
                model_id="m", region="us-east-1", messages=[{"role": "user", "content": "hi"}],
                temperature=0.1, max_tokens=200,
            )
