"""
End-to-end integration tests for POST /api/v2/platform/connections.

Strategy
────────
* `platform_client` fixture provides the FastAPI test client with auth
  pre-overridden to test-org-001 / org_admin.
* `OrgConnectionRepository` methods are mocked at the class level to avoid
  the asyncpg ($1/$2) vs aiosqlite (?) placeholder incompatibility.
* `get_connection_manager()` is patched so pool creation and test_connection
  use the real SQLite test DB (sqlite_db_path fixture) without touching the
  platform DB.
* `get_crypto()` is patched to use mock_crypto (no real key-wrap/encrypt).
* The background onboarding task is awaited by patching asyncio.create_task
  to a no-op so the sync test client does not time-out.
"""

import hashlib
import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fake_row(conn_id: str, sqlite_path: str) -> dict:
    return {
        "id": conn_id,
        "org_id": "test-org-001",
        "display_name": "Test SQLite DB",
        "db_type": "sqlite",
        "host_encrypted": "localhost",
        "port": 0,
        "database_name_encrypted": sqlite_path,
        "username_encrypted": "test",
        "encrypted_password": "test",
        "encryption_key_id": "test-key",
        "ssl_mode": "disable",
        "is_primary": False,
        "status": "active",
        "last_tested_at": None,
    }


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestAddConnectionEndpoint:

    def test_add_sqlite_connection_returns_201(
        self, platform_client, sqlite_db_path, mock_crypto
    ):
        """Happy path: register a new SQLite connection, expect 201."""
        conn_id = str(uuid.uuid4())
        row = _fake_row(conn_id, sqlite_db_path)

        mock_repo = MagicMock()
        mock_repo.list_by_org = AsyncMock(return_value=[])
        mock_repo.create = AsyncMock(return_value=row)
        mock_repo.update_test_result = AsyncMock(return_value=None)
        mock_repo.get_by_id = AsyncMock(return_value=row)

        mock_manager = MagicMock()
        mock_manager.test_connection = AsyncMock(return_value={
            "success": True,
            "latency_ms": 12,
            "message": "Connected",
            "server_version": "3.42",
            "tables_count": 3,
        })
        mock_manager.build_pool_from_plaintext = AsyncMock(return_value=None)

        with patch("app.api.v2.routes.is_platform_db_available", return_value=True), \
             patch("app.api.v2.routes.get_platform_db", return_value=MagicMock()), \
             patch("app.api.v2.routes.OrgConnectionRepository", return_value=mock_repo), \
             patch("app.api.v2.routes.get_crypto", return_value=mock_crypto), \
             patch("app.api.v2.routes.get_connection_manager", return_value=mock_manager), \
             patch("asyncio.create_task"):

            resp = platform_client.post(
                "/api/v2/platform/connections",
                json={
                    "display_name": "Test SQLite DB",
                    "db_type": "sqlite",
                    "host": "localhost",
                    "port": 5432,
                    "database_name": sqlite_db_path,
                    "username": "test",
                    "password": "test",
                    "ssl_mode": "disable",
                    "is_primary": False,
                },
            )

        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["connection_id"] == conn_id
        assert data["display_name"] == "Test SQLite DB"
        assert data["db_type"] == "sqlite"
        assert data["test_passed"] is True
        assert data["status"] == "active"
        assert data["tables_count"] == 3

    def test_add_connection_test_failure_still_returns_201(
        self, platform_client, sqlite_db_path, mock_crypto
    ):
        """Even if the connectivity test fails, the row is created and we return 201."""
        conn_id = str(uuid.uuid4())
        row = _fake_row(conn_id, sqlite_db_path)
        row["status"] = "error"

        mock_repo = MagicMock()
        mock_repo.list_by_org = AsyncMock(return_value=[])
        mock_repo.create = AsyncMock(return_value=row)
        mock_repo.update_test_result = AsyncMock(return_value=None)
        mock_repo.get_by_id = AsyncMock(return_value=row)

        mock_manager = MagicMock()
        mock_manager.test_connection = AsyncMock(return_value={
            "success": False,
            "latency_ms": 0,
            "message": "Connection refused",
            "server_version": None,
            "tables_count": 0,
        })
        mock_manager.build_pool_from_plaintext = AsyncMock(return_value=None)

        with patch("app.api.v2.routes.is_platform_db_available", return_value=True), \
             patch("app.api.v2.routes.get_platform_db", return_value=MagicMock()), \
             patch("app.api.v2.routes.OrgConnectionRepository", return_value=mock_repo), \
             patch("app.api.v2.routes.get_crypto", return_value=mock_crypto), \
             patch("app.api.v2.routes.get_connection_manager", return_value=mock_manager), \
             patch("asyncio.create_task"):

            resp = platform_client.post(
                "/api/v2/platform/connections",
                json={
                    "display_name": "Bad DB",
                    "db_type": "postgresql",
                    "host": "bad-host",
                    "port": 5432,
                    "database_name": "nonexistent",
                    "username": "user",
                    "password": "pass",
                },
            )

        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["test_passed"] is False
        assert data["status"] == "error"
        assert data["message"] == "Connection refused"

    def test_add_connection_auth_required(self, platform_client_raw_auth):
        """Without a valid API key the endpoint returns 401."""
        resp = platform_client_raw_auth.post(
            "/api/v2/platform/connections",
            json={
                "display_name": "x",
                "db_type": "sqlite",
                "host": "localhost",
                "port": 5432,
                "database_name": "db",
                "username": "u",
                "password": "p",
            },
        )
        assert resp.status_code == 401

    def test_add_connection_connection_limit_enforced(
        self, platform_client, sqlite_db_path, mock_crypto
    ):
        """Returns 409 when the org is already at the MAX_POOLS_PER_ORG limit."""
        existing = [
            {"status": "active", "id": str(uuid.uuid4())}
            for _ in range(10)  # > MAX_POOLS_PER_ORG (default 10)
        ]

        mock_repo = MagicMock()
        mock_repo.list_by_org = AsyncMock(return_value=existing)

        mock_manager = MagicMock()

        with patch("app.api.v2.routes.is_platform_db_available", return_value=True), \
             patch("app.api.v2.routes.get_platform_db", return_value=MagicMock()), \
             patch("app.api.v2.routes.OrgConnectionRepository", return_value=mock_repo), \
             patch("app.api.v2.routes.get_crypto", return_value=mock_crypto), \
             patch("app.api.v2.routes.get_connection_manager", return_value=mock_manager), \
             patch("app.api.v2.routes.settings") as mock_settings:

            mock_settings.MAX_POOLS_PER_ORG = 5  # cap is 5, we have 10 → 409

            resp = platform_client.post(
                "/api/v2/platform/connections",
                json={
                    "display_name": "New DB",
                    "db_type": "sqlite",
                    "host": "localhost",
                    "port": 5432,
                    "database_name": "db",
                    "username": "u",
                    "password": "p",
                },
            )

        assert resp.status_code == 409

    def test_add_connection_invalid_db_type(self, platform_client):
        """db_type not in the allowed set returns 422."""
        resp = platform_client.post(
            "/api/v2/platform/connections",
            json={
                "display_name": "MongoConn",
                "db_type": "mongodb",
                "host": "localhost",
                "port": 27017,
                "database_name": "test",
                "username": "u",
                "password": "p",
            },
        )
        assert resp.status_code == 422

    def test_add_connection_missing_required_fields(self, platform_client):
        """Missing password returns 422."""
        resp = platform_client.post(
            "/api/v2/platform/connections",
            json={
                "display_name": "DB",
                "db_type": "sqlite",
                "host": "localhost",
                "port": 5432,
                "database_name": "db",
                "username": "u",
                # password omitted
            },
        )
        assert resp.status_code == 422


class TestAddConnectionWithDHIS2:

    def test_dhis2_extra_options_accepted(
        self, platform_client, sqlite_db_path, mock_crypto
    ):
        """extra_options.dhis2_api_url is stored and background seeder is triggered."""
        conn_id = str(uuid.uuid4())
        row = _fake_row(conn_id, sqlite_db_path)

        mock_repo = MagicMock()
        mock_repo.list_by_org = AsyncMock(return_value=[])
        mock_repo.create = AsyncMock(return_value=row)
        mock_repo.update_test_result = AsyncMock(return_value=None)
        mock_repo.get_by_id = AsyncMock(return_value=row)

        mock_manager = MagicMock()
        mock_manager.test_connection = AsyncMock(return_value={
            "success": True,
            "latency_ms": 5,
            "message": "Connected",
            "server_version": "14.5",
            "tables_count": 42,
        })
        mock_manager.build_pool_from_plaintext = AsyncMock(return_value=None)

        task_calls = []

        def _capture_task(coro):
            task_calls.append(coro)
            coro.close()  # prevent "coroutine was never awaited" warning
            return MagicMock()

        with patch("app.api.v2.routes.is_platform_db_available", return_value=True), \
             patch("app.api.v2.routes.get_platform_db", return_value=MagicMock()), \
             patch("app.api.v2.routes.OrgConnectionRepository", return_value=mock_repo), \
             patch("app.api.v2.routes.get_crypto", return_value=mock_crypto), \
             patch("app.api.v2.routes.get_connection_manager", return_value=mock_manager), \
             patch("asyncio.create_task", side_effect=_capture_task):

            resp = platform_client.post(
                "/api/v2/platform/connections",
                json={
                    "display_name": "DHIS2 Prod DB",
                    "db_type": "postgresql",
                    "host": "dhis2.example.org",
                    "port": 5432,
                    "database_name": "dhis2",
                    "username": "dhis",
                    "password": "secret",
                    "extra_options": {
                        "dhis2_api_url": "https://dhis2.example.org",
                    },
                },
            )

        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["test_passed"] is True
        # Verify that create_task was called (background onboarding scheduled)
        assert len(task_calls) == 1


class TestDHIS2MetadataSeeder:
    """Unit tests for seed_dhis2_metadata independently of the HTTP layer."""

    @pytest.mark.asyncio
    async def test_seed_returns_cleanly_on_api_error(self):
        """If the DHIS2 API is unreachable the seeder logs a warning and returns."""
        import httpx
        from app.services.dhis2_metadata import seed_dhis2_metadata

        mock_pool = MagicMock()

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            instance.get = AsyncMock(side_effect=httpx.ConnectError("refused"))
            mock_client_cls.return_value = instance

            # Should not raise
            await seed_dhis2_metadata(
                connection_id="conn-001",
                org_id="org-001",
                dhis2_api_url="https://bad-dhis2.example.org",
                username="admin",
                password="district",
                platform_pool=mock_pool,
            )

    @pytest.mark.asyncio
    async def test_seed_paginates_and_upserts(self):
        """Seeder paginates through all results and calls db.execute for each item."""
        import httpx
        from app.services.dhis2_metadata import seed_dhis2_metadata

        # Two data elements on the first page, empty second page → one batch
        page1_data = {
            "dataElements": [
                {"id": "uid001", "displayName": "ANC 1st visit", "description": ""},
                {"id": "uid002", "displayName": "ANC 4th visit", "description": ""},
            ]
        }
        page2_data = {"dataElements": []}
        # indicators and org units return empty immediately
        empty_page = {"indicators": [], "organisationUnits": []}

        responses = {
            "dataElements": [page1_data, page2_data],
            "indicators": [empty_page],
            "organisationUnits": [empty_page],
        }
        call_counts = {"dataElements": 0, "indicators": 0, "organisationUnits": 0}

        async def _mock_get(url, **kwargs):
            for key in responses:
                if key in url:
                    idx = call_counts[key]
                    call_counts[key] += 1
                    body = list(responses[key])[idx] if idx < len(responses[key]) else {key: []}
                    mock_resp = MagicMock()
                    mock_resp.raise_for_status = MagicMock()
                    mock_resp.json = MagicMock(return_value=body)
                    return mock_resp
            return MagicMock(raise_for_status=MagicMock(), json=MagicMock(return_value={}))

        execute_calls = []

        class _FakeConn:
            async def execute(self, sql, *args):
                execute_calls.append(args)

        class _FakePool:
            def acquire(self):
                import contextlib
                @contextlib.asynccontextmanager
                async def _ctx():
                    yield _FakeConn()
                return _ctx()

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            instance.get = _mock_get
            mock_client_cls.return_value = instance

            await seed_dhis2_metadata(
                connection_id="conn-001",
                org_id="org-001",
                dhis2_api_url="https://dhis2.example.org",
                username="admin",
                password="district",
                platform_pool=_FakePool(),
            )

        # 2 data elements → 2 execute calls
        assert len(execute_calls) == 2
        # First arg to execute is the UUID id — second is connection_id
        assert execute_calls[0][1] == "conn-001"
        assert execute_calls[1][1] == "conn-001"
