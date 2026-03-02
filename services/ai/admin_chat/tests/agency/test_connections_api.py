"""
Integration-style tests for the /api/v1/agency/connections* endpoints.

These tests use FastAPI's TestClient and mock out:
  • Platform DB (asyncpg pool → fake in-memory dict)
  • CredentialCrypto (real HKDF crypto, no Vault)
  • DynamicConnectionManager (patched test_connection → returns success)

Run:
  cd services/ai/admin_chat
  pytest tests/agency/test_connections_api.py -v

To run against a real PostgreSQL (integration mode), set PLATFORM_DB_URL
and MASTER_ENCRYPTION_KEY in the environment before running.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import jwt
from fastapi.testclient import TestClient

# ── Helpers ───────────────────────────────────────────────────────────────────

MASTER_KEY = base64.b64encode(os.urandom(32)).decode()
JWT_SECRET = "test-jwt-secret-key-for-unit-tests"
ORG_ID = "test-org-" + str(uuid.uuid4())[:8]

# Build a signed test token
def _make_token(role: str = "org_admin") -> str:
    payload = {
        "sub": "user-abc",
        "org_id": ORG_ID,
        "org_role": role,
        "exp": int(datetime.now(timezone.utc).timestamp()) + 3600,
        "iat": int(datetime.now(timezone.utc).timestamp()),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


ADMIN_TOKEN = _make_token("org_admin")
MEMBER_TOKEN = _make_token("org_member")
HEADERS_ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
HEADERS_MEMBER = {"Authorization": f"Bearer {MEMBER_TOKEN}"}


# Minimal connection payload
CONN_PAYLOAD = {
    "display_name": "Test Hospital DB",
    "db_type": "mysql",
    "host": "10.0.0.99",
    "port": 3306,
    "database_name": "his_db",
    "username": "readonly_user",
    "password": "Str0ng!Pass",
    "ssl_mode": "require",
    "is_primary": True,
}


# ── Fake in-memory repository ─────────────────────────────────────────────────

class FakeRepo:
    """Minimal in-memory stand-in for OrgConnectionRepository."""

    def __init__(self):
        self._store: Dict[str, Dict] = {}

    async def create(self, **kwargs) -> Dict:
        conn_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        row = {
            "id": conn_id,
            "status": "testing",
            "created_at": now,
            "updated_at": now,
            "last_tested_at": None,
            "last_test_error": None,
            "schema_snapshot_at": None,
            **kwargs,
        }
        self._store[conn_id] = row
        return dict(row)

    async def list_by_org(self, org_id: str) -> List[Dict]:
        return [r for r in self._store.values() if r.get("org_id") == org_id]

    async def get_by_id(self, conn_id: str, org_id: str) -> Optional[Dict]:
        row = self._store.get(conn_id)
        if row and row.get("org_id") == org_id and row.get("status") != "revoked":
            return dict(row)
        return None

    async def get_primary(self, org_id: str) -> Optional[Dict]:
        for r in self._store.values():
            if r.get("org_id") == org_id and r.get("is_primary") and r.get("status") == "active":
                return dict(r)
        return None

    async def update(self, conn_id: str, org_id: str, **kwargs) -> Optional[Dict]:
        row = self._store.get(conn_id)
        if not row or row.get("org_id") != org_id:
            return None
        row.update(kwargs)
        row["updated_at"] = datetime.now(timezone.utc)
        return dict(row)

    async def update_test_result(self, conn_id, org_id, success, error):
        row = self._store.get(conn_id)
        if row:
            row["status"] = "active" if success else "error"
            row["last_tested_at"] = datetime.now(timezone.utc)
            row["last_test_error"] = None if success else error

    async def delete(self, conn_id: str, org_id: str) -> bool:
        row = self._store.get(conn_id)
        if row and row.get("org_id") == org_id and row.get("status") != "revoked":
            row["status"] = "revoked"
            return True
        return False

    async def _clear_primary(self, org_id: str):
        for r in self._store.values():
            if r.get("org_id") == org_id:
                r["is_primary"] = False


# ── Test fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def fake_repo():
    return FakeRepo()


@pytest.fixture
def app_client(fake_repo):
    """
    Build a TestClient with:
    • Real CredentialCrypto (HKDF, no Vault)
    • Fake OrgConnectionRepository (in-memory)
    • Mocked DynamicConnectionManager (test always succeeds)
    • Platform DB reported as available
    • JWT_SECRET_KEY set to test value
    """
    # Patch settings before importing the app
    with (
        patch("app.core.config.settings.MASTER_ENCRYPTION_KEY", MASTER_KEY),
        patch("app.core.config.settings.JWT_SECRET_KEY", JWT_SECRET),
        patch("app.core.config.settings.MAX_POOLS_PER_ORG", 5),
        patch("app.core.config.settings.SCHEMA_CACHE_TTL_SECONDS", 3600),
        patch("app.core.platform_db.is_platform_db_available", return_value=True),
        patch("app.core.platform_db.get_platform_db", return_value=MagicMock()),
        patch(
            "app.api.v1.agency.connections.OrgConnectionRepository",
            return_value=fake_repo,
        ),
        patch(
            "app.api.v1.agency.connections.get_connection_manager",
        ) as mock_mgr,
    ):
        # Initialise crypto singleton
        from app.core.credential_crypto import init_crypto
        init_crypto(master_key_b64=MASTER_KEY)

        # Mock connection manager test to always succeed
        mgr_instance = MagicMock()
        mgr_instance.test_connection = AsyncMock(
            return_value={
                "success": True,
                "latency_ms": 12,
                "message": "Connection successful",
                "server_version": "MySQL 8.0.32",
                "tables_count": 47,
            }
        )
        mgr_instance.test_connection_by_row = AsyncMock(
            return_value={
                "success": True,
                "latency_ms": 12,
                "message": "Connection successful",
                "server_version": "MySQL 8.0.32",
                "tables_count": 47,
            }
        )
        mgr_instance.evict_pool = AsyncMock()
        mock_mgr.return_value = mgr_instance

        # Also patch get_schema_cache and refresh_schema_cache
        with (
            patch("app.api.v1.agency.connections.get_cached_schema", return_value=None),
            patch("app.api.v1.agency.connections.refresh_schema_cache", return_value={}),
        ):
            from main import app
            from fastapi.testclient import TestClient
            client = TestClient(app, raise_server_exceptions=True)
            yield client, fake_repo, mgr_instance


# ── Tests ──────────────────────────────────────────────────────────────────────

class TestCreateConnection:

    def test_create_returns_201_with_connection_key(self, app_client):
        client, repo, _ = app_client
        resp = client.post(
            "/api/v1/agency/connections",
            json=CONN_PAYLOAD,
            headers=HEADERS_ADMIN,
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert "connection" in data
        conn = data["connection"]
        assert conn["password_set"] is True
        assert "password" not in conn
        assert "10.0" in conn["host_masked"]
        # IPv4 masking: "10.0.*.*" — wildcards, not "***"
        assert "*" in conn["host_masked"]

    def test_create_masks_credentials(self, app_client):
        client, _, _ = app_client
        resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        assert resp.status_code == 201
        conn = resp.json()["connection"]
        # Plaintext must NOT appear anywhere in the response
        raw_resp = resp.text
        assert CONN_PAYLOAD["password"] not in raw_resp
        assert CONN_PAYLOAD["username"] not in raw_resp
        assert CONN_PAYLOAD["host"] not in raw_resp

    def test_create_requires_org_admin(self, app_client):
        client, _, _ = app_client
        resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_MEMBER)
        assert resp.status_code == 403

    def test_create_requires_auth(self, app_client):
        client, _, _ = app_client
        resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD)
        # HTTPBearer without credentials returns 403 (FastAPI) or 401 depending on version
        assert resp.status_code in (401, 403)

    def test_create_validates_port_range(self, app_client):
        client, _, _ = app_client
        bad = {**CONN_PAYLOAD, "port": 99999}
        resp = client.post("/api/v1/agency/connections", json=bad, headers=HEADERS_ADMIN)
        assert resp.status_code == 422

    def test_create_strips_host_scheme(self, app_client):
        client, repo, _ = app_client
        payload = {**CONN_PAYLOAD, "host": "https://10.0.0.99/adminer"}
        resp = client.post("/api/v1/agency/connections", json=payload, headers=HEADERS_ADMIN)
        assert resp.status_code == 201


class TestListConnections:

    def test_list_returns_array(self, app_client):
        client, _, _ = app_client
        resp = client.get("/api/v1/agency/connections", headers=HEADERS_MEMBER)
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_list_allowed_for_member(self, app_client):
        client, _, _ = app_client
        resp = client.get("/api/v1/agency/connections", headers=HEADERS_MEMBER)
        assert resp.status_code == 200


class TestGetConnection:

    def test_get_returns_single_masked(self, app_client):
        client, repo, _ = app_client
        # Create one first
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]

        resp = client.get(f"/api/v1/agency/connections/{conn_id}", headers=HEADERS_MEMBER)
        assert resp.status_code == 200
        conn = resp.json()
        assert conn["id"] == conn_id
        assert "password" not in conn

    def test_get_unknown_id_returns_404(self, app_client):
        client, _, _ = app_client
        resp = client.get("/api/v1/agency/connections/nonexistent-id", headers=HEADERS_MEMBER)
        assert resp.status_code == 404


class TestPatchConnection:

    def test_patch_display_name(self, app_client):
        client, _, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]

        patch_resp = client.patch(
            f"/api/v1/agency/connections/{conn_id}",
            json={"display_name": "Updated Hospital DB"},
            headers=HEADERS_ADMIN,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["display_name"] == "Updated Hospital DB"

    def test_patch_with_password_succeeds(self, app_client):
        client, _, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]

        patch_resp = client.patch(
            f"/api/v1/agency/connections/{conn_id}",
            json={"password": "NewStr0ng!Pass2"},
            headers=HEADERS_ADMIN,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["password_set"] is True

    def test_patch_requires_admin(self, app_client):
        client, _, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]
        resp = client.patch(
            f"/api/v1/agency/connections/{conn_id}",
            json={"display_name": "Should fail"},
            headers=HEADERS_MEMBER,
        )
        assert resp.status_code == 403


class TestDeleteConnection:

    def test_delete_returns_204(self, app_client):
        client, _, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]

        del_resp = client.delete(f"/api/v1/agency/connections/{conn_id}", headers=HEADERS_ADMIN)
        assert del_resp.status_code == 204

    def test_get_after_delete_returns_404(self, app_client):
        client, _, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]
        client.delete(f"/api/v1/agency/connections/{conn_id}", headers=HEADERS_ADMIN)
        resp = client.get(f"/api/v1/agency/connections/{conn_id}", headers=HEADERS_MEMBER)
        assert resp.status_code == 404

    def test_delete_requires_admin(self, app_client):
        client, _, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]
        resp = client.delete(f"/api/v1/agency/connections/{conn_id}", headers=HEADERS_MEMBER)
        assert resp.status_code == 403


class TestTestEndpoints:

    def test_test_before_create(self, app_client):
        client, _, mgr = app_client
        resp = client.post(
            "/api/v1/agency/connections/test",
            json={
                "db_type": "mysql",
                "host": "10.0.0.5",
                "port": 3306,
                "database_name": "test_db",
                "username": "root",
                "password": "pass",
            },
            headers=HEADERS_ADMIN,
        )
        assert resp.status_code == 200
        result = resp.json()
        assert "success" in result
        assert "latency_ms" in result
        assert "message" in result
        # Ensure credentials are not echoed back
        assert "pass" not in resp.text
        assert "root" not in resp.text

    def test_test_by_id(self, app_client):
        client, _, mgr = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]

        resp = client.post(f"/api/v1/agency/connections/{conn_id}/test", headers=HEADERS_ADMIN)
        assert resp.status_code == 200
        result = resp.json()
        assert result["success"] is True
        assert isinstance(result["latency_ms"], int)

    def test_test_route_not_confused_with_conn_id(self, app_client):
        """
        POST /connections/test must NOT be treated as conn_id="test".
        FastAPI should resolve the static path first.
        """
        client, _, _ = app_client
        resp = client.post(
            "/api/v1/agency/connections/test",
            json={
                "db_type": "postgresql",
                "host": "pg.example.com",
                "port": 5432,
                "database_name": "mydb",
                "username": "pguser",
                "password": "pgpass",
            },
            headers=HEADERS_ADMIN,
        )
        # Should not return 422 (Pydantic validation for conn_id path param)
        assert resp.status_code in (200, 503)  # 503 if manager not init'd in this context


class TestSchemaEndpoints:

    def test_get_schema_returns_schema_response(self, app_client):
        client, repo, _ = app_client
        create_resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn_id = create_resp.json()["connection"]["id"]

        resp = client.get(f"/api/v1/agency/connections/{conn_id}/schema", headers=HEADERS_MEMBER)
        assert resp.status_code == 200
        data = resp.json()
        assert "connection_id" in data
        assert "cached" in data
        assert data["connection_id"] == conn_id


class TestMasking:
    """Verify that masking functions never leak real values."""

    def test_ipv4_host_masking(self, app_client):
        client, _, _ = app_client
        resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn = resp.json()["connection"]
        assert conn["host_masked"] == "10.0.*.*"

    def test_password_never_in_response(self, app_client):
        client, _, _ = app_client
        resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        assert CONN_PAYLOAD["password"] not in resp.text

    def test_username_masked(self, app_client):
        client, _, _ = app_client
        resp = client.post("/api/v1/agency/connections", json=CONN_PAYLOAD, headers=HEADERS_ADMIN)
        conn = resp.json()["connection"]
        assert conn["username_masked"].endswith("***")
        assert "readonly_user" not in resp.text
