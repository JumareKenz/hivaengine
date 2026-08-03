"""
Tests for the USE_SHARED_LLM_CLIENT flag added to app/services/groq_client.py.

Two things must both hold:
1. Flag off (the default) -> OpenRouterClient.generate() behaves exactly as
   before this change: the private aiohttp + CircuitBreaker path runs, and
   shared.llm is never even imported.
2. Flag on -> generate() delegates to shared.llm.SharedLLMClient and returns
   the same shape of result, with errors still surfaced as RuntimeError so
   existing callers' except clauses don't need to change.
"""

from unittest.mock import AsyncMock, patch

import pytest

from app.services.groq_client import OpenRouterClient


@pytest.fixture(autouse=True)
def _isolated_client():
    """Fresh client + reset circuit breaker per test, matching the
    reset_circuit_breakers convention in tests/conftest.py."""
    client = OpenRouterClient()
    client.api_key = "test-key"
    yield client
    client.circuit.reset()


@pytest.mark.asyncio
async def test_flag_off_uses_legacy_path_and_never_imports_shared_llm(_isolated_client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", False)

    with patch.object(
        _isolated_client, "_call_api", new=AsyncMock(return_value="legacy answer")
    ) as mock_call_api, patch.object(
        _isolated_client, "_generate_via_shared_client", new=AsyncMock()
    ) as mock_shared_path:
        result = await _isolated_client.generate("hi")

    assert result == "legacy answer"
    mock_call_api.assert_awaited_once()
    mock_shared_path.assert_not_called()


@pytest.mark.asyncio
async def test_flag_on_delegates_to_shared_client(_isolated_client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)

    with patch(
        "shared.llm.client.call_openai_compatible", new=AsyncMock(return_value="shared answer")
    ) as mock_call, patch.object(
        _isolated_client, "_call_api", new=AsyncMock()
    ) as mock_legacy_call:
        result = await _isolated_client.generate("hi", system_prompt="be terse")

    assert result == "shared answer"
    mock_call.assert_awaited_once()
    mock_legacy_call.assert_not_called()
    sent_messages = mock_call.await_args.kwargs["messages"]
    assert sent_messages[0] == {"role": "system", "content": "be terse"}
    assert sent_messages[1] == {"role": "user", "content": "hi"}


@pytest.mark.asyncio
async def test_flag_on_wraps_provider_errors_as_runtime_error(_isolated_client, monkeypatch):
    from app.core.config import settings
    from shared.llm.errors import LLMError

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)

    with patch(
        "shared.llm.client.call_openai_compatible", new=AsyncMock(side_effect=LLMError("provider down"))
    ):
        with pytest.raises(RuntimeError, match="provider down"):
            await _isolated_client.generate("hi")
