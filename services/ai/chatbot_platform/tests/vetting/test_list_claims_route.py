"""
Integration tests for GET /api/v1/vetting/claims — the claim-discovery route added to close the
"no route exists to list a tenant's claims" gap (see the HIVA orchestrator's For-Each Fan-Out /
Executive Copilot increments).

This route depends on vetting.py's `_require_vetting_scope` (a require_scoped_org("vetting")
closure, not chatbot_platform's own `get_db`) — it reads the requesting org's `hip_agency_id` and
queries the separate HIP MySQL claims database. So these tests override `_require_vetting_scope`
directly with an in-memory Organization instead of going through the full org-creation/API-key
HTTP flow: it's a tighter test of this route's own logic, and it sidesteps this repo's pre-existing
SQLite test-DB flakiness (confirmed unrelated to this change — tests/unit/test_organization.py,
untouched by this work, fails identically with "no such table: organizations" when run standalone
in this environment).
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.vetting import _require_vetting_scope
from app.core.config import settings
from app.core.database import get_db
from app.models.organization import Organization
from main import app


def _make_org(*, hip_agency_id: int | None) -> Organization:
    return Organization(
        id=uuid.uuid4(),
        name="Vetting Claims Test Org",
        slug="vetting-claims-test-org",
        state_code="VCT",
        contact_email="vetting-claims@example.com",
        hip_agency_id=hip_agency_id,
    )


async def _override_get_db():
    """A fresh engine per test, bound to that test's own event loop.

    list_claims() now also resolves a per-org 'vetting' connection (app/core/hip_pool_manager.py)
    before falling back to the legacy hip_agency_id path, so it needs a real db session too —
    unlike before this change. app.core.database's module-level engine is created once at import
    time and binds to whichever event loop first uses it; reusing it across pytest-asyncio's
    function-scoped loops (one per test) raises "attached to a different loop". A fresh engine
    per test, same real DATABASE_URL, sidesteps that — same pattern as tests/conftest.py's own
    per-test engine, just against Postgres instead of SQLite (this org_id is never persisted, so
    the queries below only ever need to prove "no matching row", not read real data)."""
    engine = create_async_engine(settings.DATABASE_URL, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def unmapped_org_client():
    app.dependency_overrides[_require_vetting_scope] = lambda: _make_org(hip_agency_id=None)
    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def mapped_org_client():
    app.dependency_overrides[_require_vetting_scope] = lambda: _make_org(hip_agency_id=90)
    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_claims_requires_hip_agency_id(unmapped_org_client):
    """An org with no registered 'vetting' connection (app/core/hip_pool_manager.py) and no
    hip_agency_id has no way to know which claims are theirs — the route must refuse to guess
    rather than silently return an empty (or worse, cross-tenant) list."""
    response = await unmapped_org_client.get(
        "/api/v1/vetting/claims", params={"since": "2026-07-01T00:00:00Z"}
    )
    assert response.status_code == 422
    assert "No claims database is configured" in response.json()["detail"]["message"]


@pytest.mark.asyncio
async def test_list_claims_since_is_required(mapped_org_client):
    response = await mapped_org_client.get("/api/v1/vetting/claims")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_list_claims_limit_is_bounded(mapped_org_client):
    response = await mapped_org_client.get(
        "/api/v1/vetting/claims", params={"since": "2026-07-01T00:00:00Z", "limit": 51}
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_list_claims_happy_path_is_scoped_to_the_orgs_agency(mapped_org_client):
    """Proves the route resolves org -> hip_agency_id and passes it through to the data loader —
    the actual tenant-scoping mechanism this whole route exists to provide."""
    mock_rows = [
        {"claim_id": "CLM0657298413", "created_at": "2026-07-31T09:40:00Z", "status": None, "total_amount": 45000.0},
        {"claim_id": "CLM0657298414", "created_at": "2026-07-30T08:10:00Z", "status": "submitted", "total_amount": 12000.0},
    ]

    with patch("app.core.hip_connection.get_hip_pool", new_callable=AsyncMock) as mock_get_pool:
        mock_connection = MagicMock()
        mock_pool = MagicMock()
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=mock_connection)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_get_pool.return_value = mock_pool

        with patch(
            "app.services.vetting.data_loader.VettingDataLoader.list_recent_claims",
            new_callable=AsyncMock,
        ) as mock_list:
            mock_list.return_value = mock_rows

            response = await mapped_org_client.get(
                "/api/v1/vetting/claims", params={"since": "2026-07-01T00:00:00Z", "limit": 10}
            )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert [c["claim_id"] for c in body["claims"]] == ["CLM0657298413", "CLM0657298414"]

    _, kwargs = mock_list.call_args
    assert kwargs["agency_id"] == 90
    assert kwargs["limit"] == 10


@pytest.mark.asyncio
async def test_list_claims_upstream_failure_is_a_clean_422(mapped_org_client):
    """A HIP connection/query failure must surface as a clean 422 (config/upstream gap), never an
    unhandled 500 — same posture as the existing /claim route's error handling."""
    with patch(
        "app.core.hip_connection.get_hip_pool", new_callable=AsyncMock, side_effect=RuntimeError("db down")
    ):
        response = await mapped_org_client.get(
            "/api/v1/vetting/claims", params={"since": "2026-07-01T00:00:00Z"}
        )
    assert response.status_code == 422
