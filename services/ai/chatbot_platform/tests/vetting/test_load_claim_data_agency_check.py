"""
VettingDataLoader.load_claim_data's cross-tenant agency check (data_loader.py).

SQL_FETCH_CLAIM_HEADER matches purely on claim_id/authorization_code/id, with no agency scoping
at all — fine for an org with its own dedicated, single-tenant connection, but a real gap for an
org sharing a multi-agency database (e.g. Hayok Medicare): without expected_agency_id, any org
holding a valid vetting-scoped key could vet another agency's claim just by knowing its claim_id.

Patches _fetch_one directly (an instance method) rather than mocking a full aiomysql connection —
the agency check runs immediately after the first fetch, before service_lines/enrollee/tariffs
are ever touched, so nothing past that first call needs mocking for these cases.
"""

from unittest.mock import AsyncMock, patch

import pytest

from app.core.exceptions import PlatformError
from app.services.vetting.data_loader import VettingDataLoader


def _claim_row(agency_id: int) -> dict:
    return {
        "claim_id": "CLM-001",
        "enrollee_id": 9001,
        "claim_date": "2026-07-01",
        "service_date": "2026-07-01",
        "total_amount": 1000.0,
        "status": "submitted",
        "provider_id": 501,
        "diagnosis": None,
        "authorization_code": "AUTH-001",
        "agency_id": agency_id,
        "id": 1,
    }


@pytest.mark.asyncio
async def test_raises_not_found_when_claim_belongs_to_a_different_agency():
    loader = VettingDataLoader()
    with patch.object(loader, "_fetch_one", new=AsyncMock(return_value=_claim_row(agency_id=42))):
        with pytest.raises(PlatformError) as exc_info:
            await loader.load_claim_data("CLM-001", connection=object(), expected_agency_id=90)

    assert exc_info.value.status_code == 404
    # Deliberately the same message/status as genuine "not found" — never confirm to the caller
    # that a claim exists under a different agency.
    assert "not found" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_allows_claim_matching_the_expected_agency():
    loader = VettingDataLoader()
    with patch.object(loader, "_fetch_one", new=AsyncMock(return_value=_claim_row(agency_id=90))):
        with patch.object(loader, "_fetch_all", new=AsyncMock(return_value=[])):
            data = await loader.load_claim_data("CLM-001", connection=object(), expected_agency_id=90)

    assert data["claim"]["agency_id"] == 90


@pytest.mark.asyncio
async def test_no_check_applied_when_expected_agency_id_is_none():
    """An org with no hip_agency_id (a dedicated, single-tenant connection) skips the check
    entirely — there's nothing to cross-check against, and every claim in that database already
    belongs to them."""
    loader = VettingDataLoader()
    with patch.object(loader, "_fetch_one", new=AsyncMock(return_value=_claim_row(agency_id=42))):
        with patch.object(loader, "_fetch_all", new=AsyncMock(return_value=[])):
            data = await loader.load_claim_data("CLM-001", connection=object(), expected_agency_id=None)

    assert data["claim"]["agency_id"] == 42
