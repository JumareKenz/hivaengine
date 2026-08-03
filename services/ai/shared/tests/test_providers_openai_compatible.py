"""
Tests for shared.llm.providers.call_openai_compatible's real usage extraction — mirrors
test_providers_bedrock.py's coverage for the other provider kind. Uses httpx.MockTransport (a
stdlib-adjacent httpx feature, no new dependency) rather than mocking the function itself, since
this is specifically about what the real HTTP response parsing does with a provider's real JSON
shape.
"""

import httpx
import pytest

from shared.llm.providers import call_openai_compatible


def _client_with_response(json_body: dict, status_code: int = 200) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=json_body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_extracts_real_usage_from_an_openai_compatible_response(monkeypatch):
    body = {
        "choices": [{"message": {"content": "  hello  "}}],
        "usage": {"prompt_tokens": 42, "completion_tokens": 8, "total_tokens": 50},
    }

    async def fake_post(self, endpoint, headers, json):
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    result = await call_openai_compatible(
        base_url="https://groq.example", api_key="k", model="m",
        messages=[{"role": "user", "content": "hi"}], temperature=0.0, max_tokens=100, timeout=5.0,
    )

    assert result.content == "hello"
    assert result.usage == {"prompt_tokens": 42, "completion_tokens": 8, "total_tokens": 50}


@pytest.mark.asyncio
async def test_missing_usage_field_degrades_to_none_not_a_crash(monkeypatch):
    body = {"choices": [{"message": {"content": "hi"}}]}  # no "usage" key at all

    async def fake_post(self, endpoint, headers, json):
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    result = await call_openai_compatible(
        base_url="https://groq.example", api_key="k", model="m",
        messages=[{"role": "user", "content": "hi"}], temperature=0.0, max_tokens=100, timeout=5.0,
    )

    assert result.content == "hi"
    assert result.usage is None
