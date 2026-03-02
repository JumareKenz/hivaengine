"""Integration tests for the query/RAG flow."""

import pytest
from unittest.mock import patch, AsyncMock


class TestPublicChat:
    """End-to-end tests for public chat endpoints."""

    @pytest.mark.asyncio
    async def test_chatbot_config_endpoint(self, client, platform_key):
        """Public can fetch chatbot config."""
        # Setup
        org_response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Public Test Org",
                "slug": "public-test",
                "state_code": "PTO",
            },
            headers={"X-Platform-Key": platform_key},
        )
        org_id = org_response.json()["id"]

        key_response = await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"label": "Public Test Key"},
            headers={"X-Platform-Key": platform_key},
        )
        api_key = key_response.json()["key"]

        chatbot_response = await client.post(
            "/api/v1/chatbots",
            json={
                "name": "Public Bot",
                "welcome_message": "Welcome to our service!",
                "brand_color": "#007bff",
            },
            headers={"X-API-Key": api_key},
        )
        slug = chatbot_response.json()["slug"]

        # Fetch config (no auth required)
        response = await client.get(f"/api/v1/chat/{slug}/config")
        assert response.status_code == 200
        data = response.json()
        assert data["welcome_message"] == "Welcome to our service!"
        assert data["brand_color"] == "#007bff"

    @pytest.mark.asyncio
    async def test_chat_query_with_mocked_llm(self, client, platform_key, mock_llm):
        """Chat query returns RAG response with mocked LLM."""
        # Setup
        org_response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Query Test Org",
                "slug": "query-test",
                "state_code": "QTO",
            },
            headers={"X-Platform-Key": platform_key},
        )
        org_id = org_response.json()["id"]

        key_response = await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"label": "Query Test Key"},
            headers={"X-Platform-Key": platform_key},
        )
        api_key = key_response.json()["key"]

        chatbot_response = await client.post(
            "/api/v1/chatbots",
            json={"name": "Query Bot"},
            headers={"X-API-Key": api_key},
        )
        chatbot_id = chatbot_response.json()["id"]
        slug = chatbot_response.json()["slug"]

        # Activate chatbot
        await client.post(
            f"/api/v1/chatbots/{chatbot_id}/activate",
            headers={"X-API-Key": api_key},
        )

        # Query (mock LLM will handle the response)
        with patch("app.services.rag_engine.call_llm", mock_llm):
            response = await client.post(
                f"/api/v1/chat/{slug}",
                json={
                    "message": "What services do you offer?",
                    "conversation_id": None,
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert "response" in data
            assert "confidence" in data


class TestConversationPersistence:
    """Tests for conversation persistence and retrieval."""

    @pytest.mark.asyncio
    async def test_conversation_listing(self, client, platform_key):
        """Org admin can list conversations."""
        # Setup
        org_response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Conv Test Org",
                "slug": "conv-test",
                "state_code": "CTO",
            },
            headers={"X-Platform-Key": platform_key},
        )
        org_id = org_response.json()["id"]

        key_response = await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"label": "Conv Test Key"},
            headers={"X-Platform-Key": platform_key},
        )
        api_key = key_response.json()["key"]

        chatbot_response = await client.post(
            "/api/v1/chatbots",
            json={"name": "Conv Bot"},
            headers={"X-API-Key": api_key},
        )
        chatbot_id = chatbot_response.json()["id"]

        # List conversations (should be empty)
        response = await client.get(
            f"/api/v1/chatbots/{chatbot_id}/conversations",
            headers={"X-API-Key": api_key},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 0
        assert data["items"] == []
