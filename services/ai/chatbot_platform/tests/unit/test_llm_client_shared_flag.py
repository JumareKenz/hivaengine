"""
Tests for the USE_SHARED_LLM_CLIENT flag added to app/services/llm_client.py.

Same two things as admin_chat's equivalent (Milestone 2) must hold:
1. Flag off (the default) -> call_llm() behaves exactly as before: the
   private Groq -> RunPod implementation runs, and shared.llm is never
   even imported.
2. Flag on -> call_llm() delegates to shared.llm.SharedLLMClient and
   returns the same shape of result, with errors still surfaced as this
   module's own LLMError so existing callers' except clauses don't change.
"""

from unittest.mock import AsyncMock, patch

import pytest

from app.core.exceptions import LLMError
import app.services.llm_client as llm_client_module
from app.services.llm_client import call_llm


@pytest.fixture(autouse=True)
def _reset_shared_client_singleton():
    """The shared client is cached as a module-level global — reset it so
    tests don't leak a stale client (built under a different flag state)
    across test runs."""
    llm_client_module._shared_llm_client = None
    yield
    llm_client_module._shared_llm_client = None


@pytest.mark.asyncio
async def test_flag_off_uses_legacy_path_and_never_imports_shared_llm(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", False)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")

    with patch(
        "app.services.llm_client._call_openai_compatible", new=AsyncMock(return_value="legacy answer")
    ) as mock_call, patch(
        "app.services.llm_client._call_llm_via_shared_client", new=AsyncMock()
    ) as mock_shared_path:
        result = await call_llm([{"role": "user", "content": "hi"}])

    assert result == "legacy answer"
    mock_call.assert_awaited_once()
    mock_shared_path.assert_not_called()


@pytest.mark.asyncio
async def test_flag_on_delegates_to_shared_client(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")

    with patch(
        "shared.llm.client.call_openai_compatible", new=AsyncMock(return_value="shared answer")
    ) as mock_call, patch(
        "app.services.llm_client._call_openai_compatible", new=AsyncMock()
    ) as mock_legacy_call:
        result = await call_llm([{"role": "user", "content": "hi"}], temperature=0.2, max_tokens=500)

    assert result == "shared answer"
    mock_call.assert_awaited_once()
    mock_legacy_call.assert_not_called()


@pytest.mark.asyncio
async def test_flag_on_wraps_provider_errors_as_llm_error(monkeypatch):
    from app.core.config import settings
    from shared.llm.errors import LLMError as SharedLLMError

    monkeypatch.setattr(settings, "USE_SHARED_LLM_CLIENT", True)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")

    with patch(
        "shared.llm.client.call_openai_compatible", new=AsyncMock(side_effect=SharedLLMError("provider down"))
    ):
        with pytest.raises(LLMError, match="provider down"):
            await call_llm([{"role": "user", "content": "hi"}])
