"""
Unit tests for the voice proxy router (app/api/v1/voice.py).

Tests are isolated — no real DB, no real voice service.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException, status

from app.api.v1.voice import _resolve_slug, _ws_url


# ── _ws_url helper ────────────────────────────────────────────────────────────

class TestWsUrl:
    def test_http_to_ws(self):
        assert _ws_url("http://localhost:8500", "/voice/stream") == "ws://localhost:8500/voice/stream"

    def test_https_to_wss(self):
        assert _ws_url("https://api.hiva.chat", "/voice/stream") == "wss://api.hiva.chat/voice/stream"

    def test_trailing_slash_stripped(self):
        assert _ws_url("http://localhost:8500/", "/voice/stream") == "ws://localhost:8500/voice/stream"


# ── _resolve_slug ─────────────────────────────────────────────────────────────

class TestResolveSlug:
    @pytest.mark.asyncio
    async def test_active_chatbot_returned(self):
        mock_chatbot = MagicMock()
        mock_chatbot.slug = "ohis-assistant"

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_chatbot

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        chatbot = await _resolve_slug("ohis-assistant", mock_db)
        assert chatbot.slug == "ohis-assistant"

    @pytest.mark.asyncio
    async def test_missing_slug_raises_404(self):
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        with pytest.raises(HTTPException) as exc_info:
            await _resolve_slug("nonexistent-bot", mock_db)

        assert exc_info.value.status_code == 404
        assert "nonexistent-bot" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_any_slug_accepted(self):
        """Prove custom org slugs work — not limited to built-in names."""
        for slug in ["ohis-assistant", "hiva-medichat", "clinical-pph", "custom-org-bot-xyz"]:
            mock_chatbot = MagicMock()
            mock_chatbot.slug = slug

            mock_result = MagicMock()
            mock_result.scalar_one_or_none.return_value = mock_chatbot

            mock_db = AsyncMock()
            mock_db.execute = AsyncMock(return_value=mock_result)

            chatbot = await _resolve_slug(slug, mock_db)
            assert chatbot.slug == slug
