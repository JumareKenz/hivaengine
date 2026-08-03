"""
Tests for shared/llm/. Verifies the three resilience patterns this package
combines actually behave as advertised: retry-on-timeout within a provider,
fallback across providers, and circuit breaking.

Run from any service's venv that has pytest + pytest-asyncio + tenacity +
httpx installed (all three already do) — see the "Verification" section of
/root/.claude/plans/splendid-conjuring-dream.md.
"""

from unittest.mock import AsyncMock, patch

import pytest

from shared.llm.client import ProviderSpec, SharedLLMClient
from shared.llm.errors import LLMError, LLMRateLimitError, LLMTimeoutError
from shared.llm.providers import ProviderCallResult

MESSAGES = [{"role": "user", "content": "hello"}]

PROVIDER_A = ProviderSpec(name="a", kind="openai_compatible", api_key="k", base_url="https://a", model="m")
PROVIDER_B = ProviderSpec(name="b", kind="openai_compatible", api_key="k", base_url="https://b", model="m")


def _result(content: str, usage: dict | None = None) -> ProviderCallResult:
    """call_openai_compatible/call_bedrock's real return shape — every mock below has to produce
    this now, not a bare string, matching the change that added real token/latency tracking."""
    return ProviderCallResult(content=content, usage=usage)


def _client(*providers, retry_attempts=3):
    """A SharedLLMClient with no real sleeping between retries."""
    return SharedLLMClient(
        providers=list(providers),
        retry_attempts=retry_attempts,
        retry_wait_min=0,
        retry_wait_max=0,
    )


@pytest.mark.asyncio
async def test_chat_success_first_provider():
    client = _client(PROVIDER_A, PROVIDER_B)
    with patch("shared.llm.client.call_openai_compatible", new=AsyncMock(return_value=_result("answer"))) as mock_call:
        result = await client.chat(MESSAGES)
    assert result == "answer"
    assert mock_call.await_count == 1


@pytest.mark.asyncio
async def test_falls_back_to_next_provider_on_error():
    client = _client(PROVIDER_A, PROVIDER_B)
    mock_call = AsyncMock(side_effect=[LLMError("provider a is down"), _result("answer from b")])
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        result = await client.chat(MESSAGES)
    assert result == "answer from b"
    assert mock_call.await_count == 2


@pytest.mark.asyncio
async def test_raises_when_every_provider_fails():
    client = _client(PROVIDER_A, PROVIDER_B)
    mock_call = AsyncMock(side_effect=[LLMError("a down"), LLMError("b down")])
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        with pytest.raises(LLMError, match="All LLM providers failed"):
            await client.chat(MESSAGES)
    assert mock_call.await_count == 2


@pytest.mark.asyncio
async def test_retries_same_provider_on_timeout_then_succeeds():
    client = _client(PROVIDER_A, PROVIDER_B, retry_attempts=3)
    mock_call = AsyncMock(side_effect=[LLMTimeoutError("slow"), _result("answer")])
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        result = await client.chat(MESSAGES)
    assert result == "answer"
    # Both calls hit provider A (retry), never fell through to B.
    assert mock_call.await_count == 2


@pytest.mark.asyncio
async def test_retry_exhausted_falls_through_to_next_provider():
    client = _client(PROVIDER_A, PROVIDER_B, retry_attempts=2)
    mock_call = AsyncMock(
        side_effect=[LLMTimeoutError("t1"), LLMTimeoutError("t2"), _result("answer from b")]
    )
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        result = await client.chat(MESSAGES)
    assert result == "answer from b"
    assert mock_call.await_count == 3  # 2 retries on A, then 1 call to B


@pytest.mark.asyncio
async def test_rate_limit_does_not_retry_same_provider():
    client = _client(PROVIDER_A, PROVIDER_B, retry_attempts=3)
    mock_call = AsyncMock(side_effect=[LLMRateLimitError("429"), _result("answer from b")])
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        result = await client.chat(MESSAGES)
    assert result == "answer from b"
    # Only 2 calls total: rate limit is not retried against the same provider.
    assert mock_call.await_count == 2


@pytest.mark.asyncio
async def test_circuit_breaker_opens_after_threshold_and_short_circuits():
    client = _client(PROVIDER_A)
    mock_call = AsyncMock(side_effect=LLMError("provider a is down"))
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        # Default failure_threshold is 5.
        for _ in range(5):
            with pytest.raises(LLMError):
                await client.chat(MESSAGES)
        calls_before = mock_call.await_count

        with pytest.raises(LLMError, match="All LLM providers failed"):
            await client.chat(MESSAGES)

    # The 6th call should have been rejected by the open circuit before
    # ever reaching the provider.
    assert mock_call.await_count == calls_before
    assert client._breakers["a"].state.value == "open"


@pytest.mark.asyncio
async def test_no_providers_configured_raises_immediately():
    client = _client()
    with pytest.raises(LLMError, match="No LLM providers configured"):
        await client.chat(MESSAGES)


@pytest.mark.asyncio
async def test_generate_wraps_chat_with_system_prompt():
    client = _client(PROVIDER_A)
    mock_call = AsyncMock(return_value=_result("answer"))
    with patch("shared.llm.client.call_openai_compatible", new=mock_call):
        result = await client.generate("hi", system_prompt="be terse")
    assert result == "answer"
    sent_messages = mock_call.await_args.kwargs["messages"]
    assert sent_messages[0] == {"role": "system", "content": "be terse"}
    assert sent_messages[1] == {"role": "user", "content": "hi"}


@pytest.mark.asyncio
class TestChatWithUsage:
    """chat_with_usage — the new increment. chat()/generate() stay byte-for-byte unchanged
    (pinned above); this covers the richer LLMResponse path directly."""

    async def test_real_usage_is_threaded_through(self):
        client = _client(PROVIDER_A)
        mock_call = AsyncMock(
            return_value=_result("answer", usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120})
        )
        with patch("shared.llm.client.call_openai_compatible", new=mock_call):
            response = await client.chat_with_usage(MESSAGES)
        assert response.content == "answer"
        assert response.usage.provider == "a"
        assert response.usage.model == "m"
        assert response.usage.prompt_tokens == 100
        assert response.usage.completion_tokens == 20
        assert response.usage.total_tokens == 120
        assert response.usage.latency_ms >= 0

    async def test_missing_usage_degrades_to_none_fields_not_a_crash(self):
        client = _client(PROVIDER_A)
        mock_call = AsyncMock(return_value=_result("answer", usage=None))
        with patch("shared.llm.client.call_openai_compatible", new=mock_call):
            response = await client.chat_with_usage(MESSAGES)
        assert response.content == "answer"
        assert response.usage.prompt_tokens is None
        assert response.usage.completion_tokens is None
        assert response.usage.total_tokens is None

    async def test_chat_is_a_thin_wrapper_returning_only_content(self):
        client = _client(PROVIDER_A)
        mock_call = AsyncMock(
            return_value=_result("answer", usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10})
        )
        with patch("shared.llm.client.call_openai_compatible", new=mock_call):
            result = await client.chat(MESSAGES)
        assert result == "answer"  # no usage leaks into chat()'s return — still a bare string
