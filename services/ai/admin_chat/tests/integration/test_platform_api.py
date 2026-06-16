"""
Integration tests for Platform API endpoints.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException


class TestOrgRegistration:
    def test_register_org_invalid_master_key(self, platform_client):
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", "master-secret"):
            resp = platform_client.post(
                "/api/v2/platform/orgs",
                json={"org_name": "Test Org", "tier": "standard"},
                headers={"X-Master-Key": "wrong"},
            )
            assert resp.status_code == 403

    def test_register_org_missing_master_key(self, platform_client):
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", "master-secret"):
            resp = platform_client.post(
                "/api/v2/platform/orgs",
                json={"org_name": "Test Org", "tier": "standard"},
            )
            assert resp.status_code == 401


class TestPlatformQuery:
    def test_query_with_invalid_key(self, platform_client_raw_auth):
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db") as mock_pool:
                with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash", new_callable=AsyncMock, return_value=None):
                    resp = platform_client_raw_auth.post(
                        "/api/v2/platform/query",
                        json={"query": "How many users?"},
                        headers={"X-API-Key": "bad-key"},
                    )
                    assert resp.status_code == 401

    def test_query_missing_connection_id(self, platform_client):
        # The endpoint returns 503 when engine is not initialised
        with patch("app.api.v2.routes.get_universal_engine", return_value=None):
            resp = platform_client.post(
                "/api/v2/platform/query",
                json={"query": "How many users?"},
                headers={"X-API-Key": "nl2sql_test-org-001_" + "a" * 32},
            )
            assert resp.status_code == 503


class TestConnectionEndpoints:
    def test_list_connections_auth_required(self, platform_client_raw_auth):
        # Without valid API key auth, endpoint returns 401
        resp = platform_client_raw_auth.get("/api/v2/platform/connections")
        assert resp.status_code == 401
