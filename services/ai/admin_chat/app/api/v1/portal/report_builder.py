"""
DHIS2 Report Builder - Analytics query endpoints.

POST /api/v1/portal/report-builder/query     - Execute analytics query
GET  /api/v1/portal/report-builder/indicators - Search indicators (dropdown)
GET  /api/v1/portal/report-builder/data-elements - Search data elements (dropdown)
GET  /api/v1/portal/report-builder/org-units  - Search org units (dropdown)

Auth: X-API-Key (org_member for read; org_admin for query)
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from app.api.v1.agency.auth import OrgUser, require_org_admin_scoped, require_org_member_scoped
from app.core.platform_db import get_platform_db, is_platform_db_available

from app.services.dhis2_analytics import get_dhis2_analytics
from app.services.dhis2_metadata_cache import get_dhis2_metadata_cache

# Real per-action HIU costs, not one flat "dhis2" number — see each name for the mapping.
_require_dhis2_analytics_query = require_org_admin_scoped(
    "dhis2", hiu_category="analytics_intelligence", hiu_action="trend_analysis",
)
_require_dhis2_nl_query = require_org_admin_scoped(
    "dhis2", hiu_category="enterprise_intelligence", hiu_action="query_database",
)
_require_dhis2_cache_refresh = require_org_admin_scoped(
    "dhis2", hiu_category="enterprise_intelligence", hiu_action="ask_simple_question",
)
_require_dhis2_lookup = require_org_member_scoped(
    "dhis2", hiu_category="enterprise_intelligence", hiu_action="ask_simple_question",
)

logger = logging.getLogger("hiva.portal.report_builder")

router = APIRouter()


# ── Models ────────────────────────────────────────────────────────────────────


class AnalyticsQueryIn(BaseModel):
    connection_id: str
    dx: List[str]  # data element/indicator UIDs or codes
    pe: List[str]  # periods (e.g., "2024Q1", "LAST_12_MONTHS")
    ou: List[str]  # org unit UIDs or "USER_ORGUNIT", "LEVEL-3"
    filters: Optional[List[str]] = None
    skip_meta: bool = True
    output_id_scheme: str = "UID"


class AnalyticsQueryOut(BaseModel):
    success: bool
    headers: Optional[List[Dict]] = None
    rows: Optional[List[List]] = None
    height: int = 0
    width: int = 0
    metadata: Optional[Dict] = None
    error: Optional[str] = None


# ── Helpers ────────────────────────────────────────────────────────────────────


def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


async def _get_active_connection(connection_id: str, org_id: str) -> Dict[str, Any]:
    """Get an active DHIS2 connection or raise 404."""
    pool = get_platform_db()
    async with pool.acquire() as db:
        row = await db.fetchrow(
            """
            SELECT id, display_name, dhis2_url, status
            FROM dhis2_connections
            WHERE id = $1 AND org_id = $2 AND status = 'active'
            """,
            connection_id, org_id,
        )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="DHIS2 connection not found or not active",
        )
    return dict(row)


# ── Query Endpoint ─────────────────────────────────────────────────────────────


@router.post(
    "/report-builder/query",
    response_model=AnalyticsQueryOut,
    summary="Execute DHIS2 analytics query",
)
async def execute_analytics_query(
    body: AnalyticsQueryIn,
    user: OrgUser = Depends(_require_dhis2_analytics_query),
    _: None = Depends(_require_platform_db),
) -> AnalyticsQueryOut:
    """Execute an analytics query against a DHIS2 instance."""
    # Verify connection belongs to org
    await _get_active_connection(body.connection_id, user.org_id)

    analytics = get_dhis2_analytics()
    result = await analytics.query_analytics(
        connection_id=body.connection_id,
        org_id=user.org_id,
        dx=body.dx,
        pe=body.pe,
        ou=body.ou,
        filters=body.filters,
        skip_meta=body.skip_meta,
        output_id_scheme=body.output_id_scheme,
    )

    return AnalyticsQueryOut(
        success=result.get("success", False),
        headers=result.get("headers"),
        rows=result.get("rows"),
        height=result.get("height", 0),
        width=result.get("width", 0),
        metadata=result.get("metadata"),
        error=result.get("error"),
    )


# ── Metadata Dropdown Endpoints ────────────────────────────────────────────────


@router.get(
    "/report-builder/indicators",
    summary="Search DHIS2 indicators (for dropdown)",
)
async def search_indicators(
    connection_id: str = Query(..., description="DHIS2 connection ID"),
    search: Optional[str] = Query(None, description="Search term"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
) -> List[Dict[str, Any]]:
    """Search cached indicators for a connection."""
    await _get_active_connection(connection_id, user.org_id)

    cache = get_dhis2_metadata_cache()
    indicators = await cache.get_indicators(connection_id, search, limit)

    # Return simplified format for dropdown
    return [
        {
            "uid": ind["uid"],
            "code": ind["code"],
            "displayName": ind["display_name"],
            "shortName": ind["short_name"],
        }
        for ind in indicators
    ]


@router.get(
    "/report-builder/data-elements",
    summary="Search DHIS2 data elements (for dropdown)",
)
async def search_data_elements(
    connection_id: str = Query(..., description="DHIS2 connection ID"),
    search: Optional[str] = Query(None, description="Search term"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
) -> List[Dict[str, Any]]:
    """Search cached data elements for a connection."""
    await _get_active_connection(connection_id, user.org_id)

    cache = get_dhis2_metadata_cache()
    data_elements = await cache.get_data_elements(connection_id, search, limit)

    return [
        {
            "uid": de["uid"],
            "code": de["code"],
            "displayName": de["display_name"],
            "shortName": de["short_name"],
            "valueType": de["value_type"],
        }
        for de in data_elements
    ]


@router.get(
    "/report-builder/org-units",
    summary="Search DHIS2 org units (for dropdown)",
)
async def search_org_units(
    connection_id: str = Query(..., description="DHIS2 connection ID"),
    search: Optional[str] = Query(None, description="Search term"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
) -> List[Dict[str, Any]]:
    """Search cached organisation units for a connection."""
    await _get_active_connection(connection_id, user.org_id)

    cache = get_dhis2_metadata_cache()
    org_units = await cache.get_org_units(connection_id, search, limit)

    return [
        {
            "uid": ou["uid"],
            "code": ou["code"],
            "displayName": ou["display_name"],
            "shortName": ou["short_name"],
            "level": ou["level"],
            "parentUid": ou["parent_uid"],
        }
        for ou in org_units
    ]


# ── Cache Refresh Endpoint ───────────────────────────────────────────────────

@router.post(
    "/report-builder/{connection_id}/refresh-cache",
    summary="Refresh metadata cache for a connection",
)
async def refresh_cache(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_cache_refresh),
    _: None = Depends(_require_platform_db),
) -> Dict[str, Any]:
    """Force-refresh the metadata cache for a connection."""
    row = await _get_active_connection(connection_id, user.org_id)

    # Get credentials
    from app.core.credential_crypto import get_crypto, _zero_bytes
    pool = get_platform_db()

    async with pool.acquire() as db:
        cred_row = await db.fetchrow(
            """
            SELECT dhis2_url, username_encrypted, password_encrypted, encryption_key_id
            FROM dhis2_connections WHERE id = $1
            """,
            connection_id,
        )

    crypto = get_crypto()
    dek = crypto.unwrap_dek(cred_row["encryption_key_id"], user.org_id)
    try:
        username = crypto.decrypt_field(cred_row["username_encrypted"], dek)
        password = crypto.decrypt_field(cred_row["password_encrypted"], dek)
    finally:
        _zero_bytes(dek)

    # Fetch and cache metadata
    cache = get_dhis2_metadata_cache()
    result = await cache.fetch_and_cache_metadata(
        dhis2_url=cred_row["dhis2_url"],
        username=username,
        password=password,
        connection_id=connection_id,
    )

    return result


# ── Natural Language Query Endpoint ─────────────────────────────────────────

class NaturalLanguageQueryIn(BaseModel):
    connection_id: str
    question: str


class NaturalLanguageQueryOut(BaseModel):
    success: bool
    question: str
    parsed: Optional[Dict[str, Any]] = None
    dx_codes: Optional[List[str]] = None
    pe_codes: Optional[List[str]] = None
    ou_codes: Optional[List[str]] = None
    headers: Optional[List[Dict]] = None
    rows: Optional[List[List]] = None
    metadata: Optional[Dict] = None
    narration: Optional[str] = None
    row_count: int = 0
    error: Optional[str] = None


@router.post(
    "/report-builder/nl-query",
    response_model=NaturalLanguageQueryOut,
    summary="Natural language query against DHIS2",
)
async def natural_language_query(
    body: NaturalLanguageQueryIn,
    user: OrgUser = Depends(_require_dhis2_nl_query),
    _: None = Depends(_require_platform_db),
) -> NaturalLanguageQueryOut:
    """
    Query DHIS2 using natural language.
    
    Example:
    - "Show me TX_CURR trend for last 4 quarters"
    - "What is HTS positivity in Lusaka?"
    - "Total patients on treatment this year"
    """
    # Verify connection belongs to org
    await _get_active_connection(body.connection_id, user.org_id)

    # Check if metadata cache exists
    cache = get_dhis2_metadata_cache()
    indicators = await cache.get_indicators(body.connection_id, limit=1)
    if not indicators:
        return NaturalLanguageQueryOut(
            success=False,
            question=body.question,
            error="Metadata not cached. Please refresh the cache first using /report-builder/{connection_id}/refresh-cache",
        )

    # Process natural language query
    nl_service = get_dhis2_nl_query()
    result = await nl_service.query(
        connection_id=body.connection_id,
        org_id=user.org_id,
        question=body.question,
    )

    return NaturalLanguageQueryOut(
        success=result.get("success", False),
        question=result.get("question"),
        parsed=result.get("parsed"),
        dx_codes=result.get("dx_codes"),
        pe_codes=result.get("pe_codes"),
        ou_codes=result.get("ou_codes"),
        headers=result.get("headers"),
        rows=result.get("rows"),
        metadata=result.get("metadata"),
        narration=result.get("narration"),
        row_count=result.get("row_count", 0),
        error=result.get("error"),
    )


# ── Helper Endpoints ──────────────────────────────────────────────────────────

@router.get(
    "/report-builder/periods",
    summary="Get available period options for queries",
)
async def get_period_options() -> List[Dict[str, str]]:
    """Return available period options that can be used in queries."""
    return [
        {"value": "LAST_MONTH", "label": "Last Month"},
        {"value": "THIS_MONTH", "label": "This Month"},
        {"value": "LAST_3_MONTHS", "label": "Last 3 Months"},
        {"value": "LAST_6_MONTHS", "label": "Last 6 Months"},
        {"value": "LAST_12_MONTHS", "label": "Last 12 Months"},
        {"value": "LAST_YEAR", "label": "Last Year"},
        {"value": "THIS_YEAR", "label": "This Year"},
        {"value": "LAST_QUARTER", "label": "Last Quarter"},
        {"value": "THIS_QUARTER", "label": "This Quarter"},
        {"value": "LAST_4_QUARTERS", "label": "Last 4 Quarters"},
    ]