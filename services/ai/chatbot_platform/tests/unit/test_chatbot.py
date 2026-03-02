"""Unit tests for chatbot management."""

import pytest


class TestChatbotLifecycle:
    """Tests for chatbot CRUD and lifecycle management."""

    @pytest.mark.asyncio
    async def test_create_chatbot(self, client, platform_key):
        """Org admin can create chatbots."""
        # Setup: Create org and API key
        org_response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Test Org",
                "slug": "test-org-chatbot",
                "state_code": "TST",
            },
            headers={"X-Platform-Key": platform_key},
        )
        org_id = org_response.json()["id"]

        key_response = await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"label": "Test Key"},
            headers={"X-Platform-Key": platform_key},
        )
        api_key = key_response.json()["key"]

        # Create chatbot
        response = await client.post(
            "/api/v1/chatbots",
            json={
                "name": "ZAMCHEMA Assistant",
                "system_prompt": "You are a helpful assistant for ZAMCHEMA.",
                "welcome_message": "Hello! How can I help you today?",
            },
            headers={"X-API-Key": api_key},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "ZAMCHEMA Assistant"
        assert data["status"] == "draft"
        assert "slug" in data

    @pytest.mark.asyncio
    async def test_chatbot_lifecycle_transitions(self, client, platform_key):
        """Test chatbot status transitions."""
        # Setup org and API key
        org_response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Lifecycle Test Org",
                "slug": "lifecycle-test",
                "state_code": "LCT",
            },
            headers={"X-Platform-Key": platform_key},
        )
        org_id = org_response.json()["id"]

        key_response = await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"label": "Lifecycle Key"},
            headers={"X-Platform-Key": platform_key},
        )
        api_key = key_response.json()["key"]

        # Create chatbot
        chatbot_response = await client.post(
            "/api/v1/chatbots",
            json={"name": "Lifecycle Bot"},
            headers={"X-API-Key": api_key},
        )
        chatbot_id = chatbot_response.json()["id"]
        assert chatbot_response.json()["status"] == "draft"

        # Activate
        response = await client.post(
            f"/api/v1/chatbots/{chatbot_id}/activate",
            headers={"X-API-Key": api_key},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "active"

        # Pause
        response = await client.post(
            f"/api/v1/chatbots/{chatbot_id}/pause",
            headers={"X-API-Key": api_key},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "paused"
