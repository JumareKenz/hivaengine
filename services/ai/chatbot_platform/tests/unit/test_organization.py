"""Unit tests for organization management."""

import pytest
from uuid import UUID


class TestOrganizationCreation:
    """Tests for organization creation and management."""

    @pytest.mark.asyncio
    async def test_create_organization_platform_admin(self, client, platform_key):
        """Platform admin can create organizations."""
        response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Zamfara State Health",
                "slug": "zamfara-health",
                "state_code": "ZAM",
                "contact_email": "admin@zamfara.gov.ng",
            },
            headers={"X-Platform-Key": platform_key},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "Zamfara State Health"
        assert data["slug"] == "zamfara-health"
        assert "id" in data

    @pytest.mark.asyncio
    async def test_create_organization_unauthorized(self, client):
        """Creating organizations requires platform admin key."""
        response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Test Org",
                "slug": "test-org",
            },
        )
        assert response.status_code == 403


class TestApiKeyManagement:
    """Tests for API key generation and revocation."""

    @pytest.mark.asyncio
    async def test_generate_api_key(self, client, platform_key):
        """Platform admin can generate API keys for organizations."""
        # First create organization
        org_response = await client.post(
            "/api/v1/organizations",
            json={
                "name": "Kano Health",
                "slug": "kano-health",
                "state_code": "KAN",
            },
            headers={"X-Platform-Key": platform_key},
        )
        org_id = org_response.json()["id"]

        # Generate API key
        response = await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"label": "Production API Key"},
            headers={"X-Platform-Key": platform_key},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["label"] == "Production API Key"
        assert "key" in data  # Full key returned only on creation
        assert "key_prefix" in data
