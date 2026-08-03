"""
Tests for the USE_SHARED_LLM_CLIENT flag added to
app/providers_rag/generator.py's GroundedGenerator._call_llm().

Flag off (the default) must behave exactly as before — the private raw
httpx call runs, and shared.llm is never imported. Flag on must delegate to
shared.llm.SharedLLMClient. The enclosing generate() loop already catches
Exception broadly, so no error-type contract to preserve here (unlike the
other three LLM clients migrated this session, which each had a specific
error type to keep matching).
"""

from unittest.mock import AsyncMock, patch

import pytest

from app.providers_rag.generator import GroundedGenerator


@pytest.fixture(autouse=True)
def _reset_shared_client_singleton():
    """The shared client is cached as a class attribute — reset it so tests
    don't leak a stale client across different flag states."""
    GroundedGenerator._shared_llm_client = None
    yield
    GroundedGenerator._shared_llm_client = None


@pytest.mark.asyncio
async def test_flag_off_uses_legacy_path_and_never_imports_shared_llm(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", False)
    generator = GroundedGenerator()

    with patch("httpx.AsyncClient") as mock_client_cls, patch.object(
        generator, "_call_llm_via_shared_client", new=AsyncMock()
    ) as mock_shared_path:
        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = lambda: {"choices": [{"message": {"content": "legacy answer"}}]}
        mock_client = mock_client_cls.return_value.__aenter__.return_value
        mock_client.post = AsyncMock(return_value=mock_response)

        result = await generator._call_llm("some context", "some query")

    assert result == "legacy answer"
    mock_shared_path.assert_not_called()


@pytest.mark.asyncio
async def test_flag_on_delegates_to_shared_client(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")
    generator = GroundedGenerator()

    with patch(
        "shared.llm.client.call_openai_compatible", new=AsyncMock(return_value="shared answer")
    ) as mock_call, patch("httpx.AsyncClient") as mock_httpx:
        result = await generator._call_llm("some context", "some query")

    assert result == "shared answer"
    mock_call.assert_awaited_once()
    mock_httpx.assert_not_called()


@pytest.mark.asyncio
async def test_flag_on_reuses_cached_client_across_calls(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")
    generator = GroundedGenerator()

    with patch("shared.llm.client.call_openai_compatible", new=AsyncMock(return_value="answer")):
        await generator._call_llm("context 1", "query 1")
        client_after_first_call = GroundedGenerator._shared_llm_client
        await generator._call_llm("context 2", "query 2")

    assert GroundedGenerator._shared_llm_client is client_after_first_call


@pytest.mark.asyncio
async def test_flag_on_propagates_provider_failure_as_exception(monkeypatch):
    from app.core.config import settings
    from shared.llm.errors import LLMError as SharedLLMError

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")
    generator = GroundedGenerator()

    with patch(
        "shared.llm.client.call_openai_compatible", new=AsyncMock(side_effect=SharedLLMError("provider down"))
    ):
        with pytest.raises(Exception, match="provider down"):
            await generator._call_llm("some context", "some query")
