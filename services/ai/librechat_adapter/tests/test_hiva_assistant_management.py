"""Unit tests for the Hiva Assistant management surface: dynamic model listing
(list_org_chatbots) and creation (create_and_activate / POST /v1/hiva-assistants).

Mirrors test_dhis2_routing.py's structure for the equivalent DHIS2 connection-picker
functionality, and test_chat_completions.py's structure for the chat-completions route.
"""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.backends.hiva_assistant import (
    HivaInsufficientBalanceError,
    HivaPermissionError,
    HivaQuotaExceededError,
    create_and_activate,
    list_org_chatbots,
    parse_slug,
)
from main import app

client = TestClient(app)


class TestParseSlug:
    def test_extracts_the_slug_segment(self):
        assert parse_slug("hiva-assistant:acme-support:Acme-Support") == "acme-support"

    def test_accepts_the_older_two_part_format(self):
        assert parse_slug("hiva-assistant:acme-support") == "acme-support"

    def test_rejects_a_missing_slug(self):
        with pytest.raises(ValueError):
            parse_slug("hiva-assistant:")


class TestListOrgChatbots:
    @pytest.mark.asyncio
    @respx.mock
    async def test_lists_active_chatbots_as_synthetic_models(self):
        respx.get("http://chatbot_platform:8400/api/v1/chatbots").mock(
            return_value=httpx.Response(200, json={
                "items": [
                    {"id": "1", "slug": "acme-support", "name": "Acme Support"},
                    {"id": "2", "slug": "beta-help", "name": "Beta Help!"},
                ],
                "total": 2, "page": 1, "page_size": 100, "pages": 1,
            })
        )
        models = await list_org_chatbots(api_key="sk-test")
        assert models == ["hiva-assistant:acme-support:Acme-Support", "hiva-assistant:beta-help:Beta-Help"]

    @pytest.mark.asyncio
    @respx.mock
    async def test_unauthorized_key_yields_no_models(self):
        respx.get("http://chatbot_platform:8400/api/v1/chatbots").mock(return_value=httpx.Response(403))
        assert await list_org_chatbots(api_key="sk-bad") == []

    @pytest.mark.asyncio
    @respx.mock
    async def test_only_requests_active_chatbots(self):
        route = respx.get("http://chatbot_platform:8400/api/v1/chatbots").mock(
            return_value=httpx.Response(200, json={"items": []})
        )
        await list_org_chatbots(api_key="sk-test")
        assert route.calls.last.request.url.params["status"] == "active"


class TestCreateAndActivate:
    @pytest.mark.asyncio
    @respx.mock
    async def test_creates_then_activates_and_returns_the_new_model_id(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(
            return_value=httpx.Response(201, json={"id": "abc-123", "slug": "new-bot", "name": "New Bot"})
        )
        activate_route = respx.post("http://chatbot_platform:8400/api/v1/chatbots/abc-123/activate").mock(
            return_value=httpx.Response(200, json={"id": "abc-123", "slug": "new-bot", "name": "New Bot", "status": "active"})
        )
        result = await create_and_activate(api_key="sk-test", name="New Bot", instructions="Be helpful.")
        assert result == {"slug": "new-bot", "name": "New Bot", "model": "hiva-assistant:new-bot:New-Bot"}
        assert activate_route.called

    @pytest.mark.asyncio
    @respx.mock
    async def test_unscoped_key_raises_permission_error(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(return_value=httpx.Response(403))
        with pytest.raises(HivaPermissionError):
            await create_and_activate(api_key="sk-test", name="New Bot", instructions=None)

    @pytest.mark.asyncio
    @respx.mock
    async def test_insufficient_balance_raises(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(return_value=httpx.Response(402))
        with pytest.raises(HivaInsufficientBalanceError):
            await create_and_activate(api_key="sk-test", name="New Bot", instructions=None)

    @pytest.mark.asyncio
    @respx.mock
    async def test_quota_exceeded_raises(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(
            return_value=httpx.Response(429, json={"detail": "Chatbot quota reached (5)"})
        )
        with pytest.raises(HivaQuotaExceededError, match="quota reached"):
            await create_and_activate(api_key="sk-test", name="New Bot", instructions=None)


class TestCreateHivaAssistantRoute:
    @respx.mock
    def test_success_returns_the_new_model_id(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(
            return_value=httpx.Response(201, json={"id": "abc-123", "slug": "new-bot", "name": "New Bot"})
        )
        respx.post("http://chatbot_platform:8400/api/v1/chatbots/abc-123/activate").mock(
            return_value=httpx.Response(200, json={})
        )
        resp = client.post(
            "/v1/hiva-assistants",
            json={"name": "New Bot", "instructions": "Be helpful."},
            headers={"Authorization": "Bearer sk-test"},
        )
        assert resp.status_code == 200
        assert resp.json()["model"] == "hiva-assistant:new-bot:New-Bot"

    def test_missing_authorization_is_401(self):
        resp = client.post("/v1/hiva-assistants", json={"name": "New Bot"})
        assert resp.status_code == 401

    @respx.mock
    def test_insufficient_balance_is_402(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(return_value=httpx.Response(402))
        resp = client.post(
            "/v1/hiva-assistants", json={"name": "New Bot"}, headers={"Authorization": "Bearer sk-test"},
        )
        assert resp.status_code == 402

    @respx.mock
    def test_unreachable_backend_is_502_not_500(self):
        respx.post("http://chatbot_platform:8400/api/v1/chatbots").mock(
            side_effect=httpx.ConnectError("Temporary failure in name resolution")
        )
        resp = client.post(
            "/v1/hiva-assistants", json={"name": "New Bot"}, headers={"Authorization": "Bearer sk-test"},
        )
        assert resp.status_code == 502
