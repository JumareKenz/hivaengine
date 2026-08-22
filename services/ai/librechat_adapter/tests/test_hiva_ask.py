"""Unit tests for the Hiva Ask concierge/router chat (app/backends/hiva_ask.py) and its
wiring into POST /v1/chat/completions."""

import json
from unittest.mock import patch

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.backends.hiva_ask import query
from main import app

client = TestClient(app)

CONFIGURED_SETTINGS = {
    "GROQ_API_KEY": "gsk-test",
    "GROQ_BASE_URL": "https://api.groq.com/openai/v1",
    "GROQ_MODEL": "openai/gpt-oss-120b",
    "REQUEST_TIMEOUT_SECONDS": 60.0,
}


def _patched_settings():
    return patch.multiple("app.backends.hiva_ask.settings", **CONFIGURED_SETTINGS)


class TestQuery:
    @pytest.mark.asyncio
    @respx.mock
    async def test_prepends_the_system_prompt(self):
        route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "Try HivaLink."}}]})
        )
        with _patched_settings():
            answer = await query(messages=[{"role": "user", "content": "I need reports from our own database"}])

        assert answer == "Try HivaLink."
        body = json.loads(route.calls.last.request.content)
        assert body["messages"][0]["role"] == "system"
        assert "HivaLink" in body["messages"][0]["content"]
        assert body["messages"][1] == {"role": "user", "content": "I need reports from our own database"}
        assert body["model"] == "openai/gpt-oss-120b"

    @pytest.mark.asyncio
    async def test_missing_groq_key_degrades_to_a_message(self):
        with patch("app.backends.hiva_ask.settings") as mock_settings:
            mock_settings.GROQ_API_KEY = ""
            answer = await query(messages=[{"role": "user", "content": "hello"}])
        assert "isn't configured" in answer.lower()

    @pytest.mark.asyncio
    @respx.mock
    async def test_unreachable_groq_degrades_to_a_message(self):
        respx.post("https://api.groq.com/openai/v1/chat/completions").mock(side_effect=httpx.ConnectError("boom"))
        with _patched_settings():
            answer = await query(messages=[{"role": "user", "content": "hello"}])
        assert "temporarily unavailable" in answer.lower()

    @pytest.mark.asyncio
    @respx.mock
    async def test_non_200_degrades_to_a_message(self):
        respx.post("https://api.groq.com/openai/v1/chat/completions").mock(return_value=httpx.Response(500))
        with _patched_settings():
            answer = await query(messages=[{"role": "user", "content": "hello"}])
        assert "temporarily unavailable" in answer.lower()

    @pytest.mark.asyncio
    @respx.mock
    async def test_sets_a_token_budget_and_low_reasoning_effort(self):
        """Regression test for the real production bug this was built to fix: gpt-oss's
        reasoning tokens share the same completion budget as the final answer, and with no
        cap at all Groq's default was small enough that reasoning alone sometimes consumed
        the whole thing — every real Hiva Ask reply came back as an empty string."""
        route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "Hi there."}}]})
        )
        with _patched_settings():
            await query(messages=[{"role": "user", "content": "hi"}])
        body = json.loads(route.calls.last.request.content)
        assert body["max_tokens"] >= 512
        assert body["reasoning_effort"] == "low"

    @pytest.mark.asyncio
    @respx.mock
    async def test_empty_content_degrades_to_a_message_instead_of_a_blank_reply(self):
        respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
        )
        with _patched_settings():
            answer = await query(messages=[{"role": "user", "content": "hi"}])
        assert answer != ""
        assert "rephrasing" in answer.lower()


class TestChatCompletionsRouting:
    @respx.mock
    def test_hiva_ask_model_routes_correctly_without_any_hiva_api_key(self):
        respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "Try DHIS2 Intelligence."}}]})
        )
        with _patched_settings():
            resp = client.post(
                "/v1/chat/completions",
                json={"model": "hiva-ask", "messages": [{"role": "user", "content": "health data trends?"}]},
            )
        assert resp.status_code == 200
        assert resp.json()["choices"][0]["message"]["content"] == "Try DHIS2 Intelligence."

    def test_hiva_ask_is_listed_in_models_without_any_api_key(self):
        resp = client.get("/v1/models")
        assert resp.status_code == 200
        ids = [m["id"] for m in resp.json()["data"]]
        assert "hiva-ask" in ids
