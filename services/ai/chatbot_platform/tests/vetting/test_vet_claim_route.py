"""
HTTP-level tests for POST /api/v1/vetting/claim — exercising the actual route function (not just
the underlying engine/data_loader in isolation, the way test_engine.py and
test_load_claim_data_agency_check.py do).

This gap is exactly what let a real bug through: after removing the request-body `org_id`
override (a cross-tenant vector — see git history), one reference to the now-deleted
`reported_org_id` variable was left behind in the engine.vet_claim() call, and no existing test
actually invoked the route function itself, so a plain NameError shipped silently — only caught
by testing a real claim end-to-end. Mocks _resolve_hip_pool and VettingEngine.vet_claim (the
service's own external boundaries — a real MySQL connection and a real Bedrock call), same
posture as test_list_claims_route.py, so this genuinely runs vet_claim()'s own code, top to
bottom, the way test_engine.py's engine-level mocks never do.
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
        name="Vet Claim Test Org",
        slug="vet-claim-test-org",
        state_code="VCT",
        contact_email="vet-claim@example.com",
        hip_agency_id=hip_agency_id,
    )


async def _override_get_db():
    """Fresh engine per test — same rationale as test_list_claims_route.py's identical helper:
    the module-level engine binds to whichever event loop first used it, which breaks across
    pytest-asyncio's function-scoped loops."""
    engine = create_async_engine(settings.DATABASE_URL, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def client_for(request):
    org = request.param
    app.dependency_overrides[_require_vetting_scope] = lambda: org
    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("client_for", [_make_org(hip_agency_id=90)], indirect=True)
async def test_vet_claim_happy_path_runs_the_route_end_to_end(client_for):
    """The real regression case: a NameError in vet_claim()'s own body (not the engine, not the
    data loader) only surfaces when the route function actually executes, top to bottom."""
    fake_result = {
        "claim_id": "CLM-001",
        "org_id": str(uuid.uuid4()),
        "vetting_status": "PASS",
        "checks": [],
        "claim_summary": {
            "claim_id": "CLM-001",
            "enrollee_id": 9001,
            "facility": "Unknown",
            "total_submitted_amount": 100.0,
            "total_recommended_amount": 100.0,
            "service_line_count": 0,
            "service_lines": [],
        },
        "ai_recommendation": None,
        "metadata": {"vetting_id": str(uuid.uuid4()), "timestamp": "2026-08-22T00:00:00Z", "duration_ms": 1, "checks_run": []},
    }

    with patch(
        "app.api.v1.vetting._resolve_hip_pool", new_callable=AsyncMock
    ) as mock_resolve_pool:
        mock_pool = MagicMock()
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_resolve_pool.return_value = mock_pool

        with patch(
            "app.services.vetting.engine.VettingEngine.vet_claim", new_callable=AsyncMock
        ) as mock_vet_claim:
            mock_vet_claim.return_value = fake_result

            response = await client_for.post(
                "/api/v1/vetting/claim", json={"claim_id": "CLM-001"}
            )

    assert response.status_code == 200
    assert response.json()["vetting_status"] == "PASS"

    # Confirms the authenticated org's own hip_agency_id was threaded through as
    # expected_agency_id — the actual cross-tenant fix — not a request-supplied value.
    _, kwargs = mock_vet_claim.call_args
    assert kwargs["expected_agency_id"] == 90


@pytest.mark.asyncio
@pytest.mark.parametrize("client_for", [_make_org(hip_agency_id=None)], indirect=True)
async def test_vet_claim_ignores_a_caller_supplied_org_id(client_for):
    """org_id was removed from VetClaimRequest entirely (a former cross-tenant vector) — a
    caller still sending it in the body must have it silently ignored, not rejected, per
    Pydantic's default extra='ignore', and it must never affect which org is used."""
    fake_result = {
        "claim_id": "CLM-001",
        "org_id": str(uuid.uuid4()),
        "vetting_status": "PASS",
        "checks": [],
        "claim_summary": {
            "claim_id": "CLM-001",
            "enrollee_id": 1,
            "facility": "Unknown",
            "total_submitted_amount": 0.0,
            "total_recommended_amount": 0.0,
            "service_line_count": 0,
            "service_lines": [],
        },
        "ai_recommendation": None,
        "metadata": {"vetting_id": str(uuid.uuid4()), "timestamp": "2026-08-22T00:00:00Z", "duration_ms": 1, "checks_run": []},
    }

    with patch(
        "app.api.v1.vetting._resolve_hip_pool", new_callable=AsyncMock
    ) as mock_resolve_pool:
        mock_pool = MagicMock()
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_resolve_pool.return_value = mock_pool

        with patch(
            "app.services.vetting.engine.VettingEngine.vet_claim", new_callable=AsyncMock
        ) as mock_vet_claim:
            mock_vet_claim.return_value = fake_result

            response = await client_for.post(
                "/api/v1/vetting/claim",
                json={"claim_id": "CLM-001", "org_id": str(uuid.uuid4())},
            )

    assert response.status_code == 200
    # _resolve_hip_pool must have been called with the authenticated org only — no org_id arg
    # exists to smuggle a different one through.
    args, _ = mock_resolve_pool.call_args
    assert args[0].hip_agency_id is None
