"""
DHIS2 Intelligence — Direct Endpoints — analytics queries and metadata lookups.

POST /api/v1/portal/connection/dhis2/{connection_id}/analytics
GET  /api/v1/portal/connection/dhis2/{connection_id}/metadata/indicators
GET  /api/v1/portal/connection/dhis2/{connection_id}/metadata/org-units
POST /api/v1/portal/connection/dhis2/{connection_id}/outlier-detection
GET  /api/v1/portal/connection/dhis2/{connection_id}/validation-rule-groups
POST /api/v1/portal/connection/dhis2/{connection_id}/validation-analysis

Auth: require_org_member (org_viewer, org_admin, or platform_admin).
Connection ownership is verified before any DHIS2 call.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member_scoped
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.services.dhis2_analytics import Dhis2AnalyticsQuery

# Real per-action HIU costs, not one flat "dhis2" number: this router ranges from cheap
# metadata lookups to genuine analytics/data-quality work — see each dependency's own name.
_require_dhis2_query = require_org_member_scoped(
    "dhis2", hiu_category="analytics_intelligence", hiu_action="trend_analysis",
)
_require_dhis2_lookup = require_org_member_scoped(
    "dhis2", hiu_category="enterprise_intelligence", hiu_action="ask_simple_question",
)
_require_dhis2_outliers = require_org_member_scoped(
    "dhis2", hiu_category="data_quality_intelligence", hiu_action="outlier_detection",
)
_require_dhis2_validation = require_org_member_scoped(
    "dhis2", hiu_category="data_quality_intelligence", hiu_action="dataset_validation",
)

logger = logging.getLogger("hiva.portal.dhis2")

router = APIRouter()


# ── Helpers ──────────────────────────────────────────────────────────────────


def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


async def _get_active_connection(connection_id: str, org_id: str) -> Dict[str, Any]:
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
            status_code=status.HTTP_403_FORBIDDEN,
            detail="DHIS2 connection not found or does not belong to your organisation",
        )
    return dict(row)


def _guess_visualization(row_count: int, periods: List[str]) -> str:
    if row_count == 0:
        return "table"
    has_time_series = any(
        kw in ";".join(periods).upper()
        for kw in ("LAST_", "MONTH", "QUARTER", "YEAR", "WEEK")
    )
    if has_time_series and row_count > 1:
        return "line_chart"
    if row_count > 5:
        return "bar_chart"
    return "table"


def _filter_stopwords(search_terms: List[str]) -> List[str]:
    """
    Filter common stopwords from search queries.

    Removes terms like:
    - "org", "unit", "organisation", "organization"
    - "show", "list", "get", "find", "search"
    - "data", "element" (when searching for actual data)
    - "indicator", "indicators" (when searching for actual indicators)
    - "me", "all", "the", "in", "for", "of"
    """
    stopwords = {
        # Metadata type words
        "org", "unit", "units", "organisation", "organization",
        "data", "element", "elements",
        "indicator", "indicators",
        # Action words
        "show", "list", "get", "find", "search", "display",
        # Common words
        "me", "all", "the", "in", "for", "of", "and", "or"
    }

    filtered = [
        term for term in search_terms
        if term.lower() not in stopwords
    ]

    # Return original if filtering would result in empty list
    return filtered if filtered else search_terms


def _build_fuzzy_search_conditions(
    search_terms: List[str],
    connection_id: str,
    field_prefix: str = ""
) -> tuple[List[str], List[Any], int]:
    """
    Build fuzzy search conditions for metadata search.

    Handles word variations (singular/plural):
    - "delivery" matches "deliveries"
    - "child" matches "children"
    - etc.

    Returns: (conditions, params, next_param_idx)
    """
    # Filter stopwords first
    search_terms = _filter_stopwords(search_terms)

    conditions = []
    search_params = [connection_id]
    param_idx = 2

    # Common word variations for health indicators
    word_variants = {
        "delivery": ["delivery", "deliveries"],
        "deliveries": ["delivery", "deliveries"],
        "child": ["child", "children"],
        "children": ["child", "children"],
        "woman": ["woman", "women"],
        "women": ["woman", "women"],
        "person": ["person", "persons", "people"],
        "facility": ["facility", "facilities"],
        "case": ["case", "cases"],
        "death": ["death", "deaths"],
        "birth": ["birth", "births"],
    }

    for term in search_terms:
        term_lower = term.lower()

        # Check if we have variants for this word
        variants = word_variants.get(term_lower, [term_lower])

        # Build OR condition for all variants of this word
        variant_conditions = []
        for variant in variants:
            pattern = f"%{variant}%"
            variant_conditions.append(
                f"({field_prefix}display_name ILIKE ${param_idx} OR {field_prefix}code ILIKE ${param_idx})"
            )
            search_params.append(pattern)
            param_idx += 1

        # Combine variants with OR, then this becomes one AND condition
        if len(variant_conditions) > 1:
            conditions.append(f"({' OR '.join(variant_conditions)})")
        else:
            conditions.append(variant_conditions[0])

    return conditions, search_params, param_idx


# ── Models: Analytics ────────────────────────────────────────────────────────


class Dhis2AnalyticsIn(BaseModel):
    dx: List[str] = Field(default_factory=list, description="Indicator/data element UIDs")
    pe: List[str] = Field(default_factory=list, description="Period codes")
    ou: List[str] = Field(default_factory=list, description="Org unit UIDs or keywords")


class Dhis2AnalyticsOut(BaseModel):
    success: bool
    columns: List[str] = ["dx", "pe", "ou", "value"]
    rows: List[Dict[str, str]] = []
    row_count: int = 0
    visualization_type: Optional[str] = None
    error: Optional[str] = None


# ── Models: Metadata ─────────────────────────────────────────────────────────


class MetadataIndicatorItem(BaseModel):
    id: str
    display_name: str
    program: Optional[str] = None


class MetadataIndicatorsOut(BaseModel):
    items: List[MetadataIndicatorItem]
    total: int
    page: int


class MetadataOrgUnitItem(BaseModel):
    id: str
    display_name: str
    level: Optional[int] = None
    parent_id: Optional[str] = None
    has_children: Optional[bool] = False


class MetadataOrgUnitsOut(BaseModel):
    items: List[MetadataOrgUnitItem]
    total: int
    page: int


class MetadataDataElementItem(BaseModel):
    id: str
    display_name: str
    value_type: Optional[str] = None


class MetadataDataElementsOut(BaseModel):
    items: List[MetadataDataElementItem]
    total: int
    page: int


# ── Endpoint 1: Analytics Query ──────────────────────────────────────────────


@router.post(
    "/connection/dhis2/{connection_id}/analytics",
    response_model=Dhis2AnalyticsOut,
    summary="Execute a direct analytics query against DHIS2",
)
async def query_analytics(
    connection_id: str,
    body: Dhis2AnalyticsIn,
    user: OrgUser = Depends(_require_dhis2_query),
    _: None = Depends(_require_platform_db),
) -> Dhis2AnalyticsOut:
    await _get_active_connection(connection_id, user.org_id)

    # Validate that at least one dimension is provided
    if not body.dx:
        return Dhis2AnalyticsOut(
            success=False,
            error="Please select at least one indicator or data element (dx dimension is required)",
        )
    if not body.pe:
        return Dhis2AnalyticsOut(
            success=False,
            error="Please select a time period (pe dimension is required)",
        )
    if not body.ou:
        return Dhis2AnalyticsOut(
            success=False,
            error="Please select at least one organisation unit (ou dimension is required)",
        )

    analytics = Dhis2AnalyticsQuery()
    try:
        result = await analytics.query_analytics(
            connection_id=connection_id,
            org_id=user.org_id,
            dx=body.dx,
            pe=body.pe,
            ou=body.ou,
            skip_meta=False,
            output_id_scheme="UID",
        )
    finally:
        await analytics.close()

    if not result.get("success"):
        return Dhis2AnalyticsOut(
            success=False,
            error=result.get("error", "Analytics query failed"),
        )

    # Resolve UIDs to human-readable names via metaData.items
    meta_items: Dict[str, Dict[str, str]] = result.get("metadata", {}).get("items", {})

    def _resolve(uid: str) -> str:
        item = meta_items.get(uid)
        if item:
            return item.get("name", uid)
        return uid

    # Map raw rows (positional list) to named dicts using header order
    headers = result.get("headers", [])
    header_names = [h.get("name", "") for h in headers]

    # Determine column indices for dx, pe, ou, value
    dx_idx = header_names.index("dx") if "dx" in header_names else 0
    pe_idx = header_names.index("pe") if "pe" in header_names else 1
    ou_idx = header_names.index("ou") if "ou" in header_names else 2
    val_idx = header_names.index("value") if "value" in header_names else 3

    formatted_rows: List[Dict[str, str]] = []
    for row in result.get("rows", []):
        formatted_rows.append({
            "dx": _resolve(row[dx_idx]) if dx_idx < len(row) else "",
            "pe": _resolve(row[pe_idx]) if pe_idx < len(row) else "",
            "ou": _resolve(row[ou_idx]) if ou_idx < len(row) else "",
            "value": row[val_idx] if val_idx < len(row) else "",
        })

    viz = _guess_visualization(len(formatted_rows), body.pe)

    return Dhis2AnalyticsOut(
        success=True,
        columns=["dx", "pe", "ou", "value"],
        rows=formatted_rows,
        row_count=len(formatted_rows),
        visualization_type=viz,
    )


# ── Endpoint 2: Metadata — Indicators ───────────────────────────────────────


@router.get(
    "/connection/dhis2/{connection_id}/metadata/indicators",
    response_model=MetadataIndicatorsOut,
    summary="List cached DHIS2 indicators for a connection",
)
async def list_indicators(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
    search: Optional[str] = Query(None, description="Filter by display name (ILIKE)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> MetadataIndicatorsOut:
    await _get_active_connection(connection_id, user.org_id)

    pool = get_platform_db()
    offset = (page - 1) * page_size

    async with pool.acquire() as db:
        if search:
            # Tokenize search: split by comma or whitespace, filter empty strings
            import re
            search_terms = [
                term.strip()
                for term in re.split(r'[,\s]+', search)
                if term.strip()
            ]

            if search_terms:
                # Build fuzzy search conditions (handles singular/plural, etc.)
                conditions, search_params, param_idx = _build_fuzzy_search_conditions(
                    search_terms, connection_id
                )
                where_clause = " AND ".join(conditions)

                # Fetch rows with pagination
                rows = await db.fetch(
                    f"""
                    SELECT uid, display_name
                    FROM dhis2_indicator_cache
                    WHERE connection_id = $1
                      AND {where_clause}
                    ORDER BY display_name
                    LIMIT ${param_idx} OFFSET ${param_idx + 1}
                    """,
                    *search_params, page_size, offset,
                )

                # Count query (no pagination params)
                total = await db.fetchval(
                    f"""
                    SELECT COUNT(*) FROM dhis2_indicator_cache
                    WHERE connection_id = $1
                      AND {where_clause}
                    """,
                    *search_params,
                )
            else:
                # Empty search - return all
                rows = await db.fetch(
                    """
                    SELECT uid, display_name
                    FROM dhis2_indicator_cache
                    WHERE connection_id = $1
                    ORDER BY display_name
                    LIMIT $2 OFFSET $3
                    """,
                    connection_id, page_size, offset,
                )
                total = await db.fetchval(
                    """
                    SELECT COUNT(*) FROM dhis2_indicator_cache
                    WHERE connection_id = $1
                    """,
                    connection_id,
                )
        else:
            rows = await db.fetch(
                """
                SELECT uid, display_name
                FROM dhis2_indicator_cache
                WHERE connection_id = $1
                ORDER BY display_name
                LIMIT $2 OFFSET $3
                """,
                connection_id, page_size, offset,
            )
            total = await db.fetchval(
                """
                SELECT COUNT(*) FROM dhis2_indicator_cache
                WHERE connection_id = $1
                """,
                connection_id,
            )

    items = [
        MetadataIndicatorItem(id=r["uid"], display_name=r["display_name"])
        for r in rows
    ]

    return MetadataIndicatorsOut(items=items, total=total or 0, page=page)


# ── Endpoint 3: Metadata — Org Units ────────────────────────────────────────


@router.get(
    "/connection/dhis2/{connection_id}/metadata/org-units",
    response_model=MetadataOrgUnitsOut,
    summary="List cached DHIS2 org units for a connection",
)
async def list_org_units(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
    search: Optional[str] = Query(None, description="Filter by display name (ILIKE)"),
    parent_id: Optional[str] = Query(None, description="Filter by parent UID (for hierarchical loading)"),
    level: Optional[int] = Query(None, description="Filter by level (1=State, 2=LGA, etc.)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> MetadataOrgUnitsOut:
    """
    List org units with optional hierarchical filtering.

    - No filters: Returns all org units (paginated)
    - parent_id=null or parent_id=ROOT: Returns root level org units (level 1)
    - parent_id={uid}: Returns children of the specified org unit
    - level={n}: Returns org units at specific level
    - search={text}: Returns matching org units (searches across all levels)
    """
    await _get_active_connection(connection_id, user.org_id)

    pool = get_platform_db()
    offset = (page - 1) * page_size

    async with pool.acquire() as db:
        # Build query based on filters
        if search:
            # Search mode - return matching org units across all levels
            # Tokenize search: split by comma or whitespace, filter empty strings
            import re
            search_terms = [
                term.strip()
                for term in re.split(r'[,\s]+', search)
                if term.strip()
            ]

            if search_terms:
                # Build fuzzy search conditions (handles singular/plural, etc.)
                conditions, search_params, param_idx = _build_fuzzy_search_conditions(
                    search_terms, connection_id, field_prefix="o."
                )
                where_clause = " AND ".join(conditions)

                rows = await db.fetch(
                    f"""
                    SELECT o.uid, o.display_name, o.level, o.parent_uid,
                           EXISTS(SELECT 1 FROM dhis2_org_unit_cache c
                                  WHERE c.connection_id = o.connection_id
                                  AND c.parent_uid = o.uid) as has_children
                    FROM dhis2_org_unit_cache o
                    WHERE o.connection_id = $1
                      AND {where_clause}
                    ORDER BY o.level, o.display_name
                    LIMIT ${param_idx} OFFSET ${param_idx + 1}
                    """,
                    *search_params, page_size, offset,
                )

                total = await db.fetchval(
                    f"""
                    SELECT COUNT(*) FROM dhis2_org_unit_cache o
                    WHERE o.connection_id = $1
                      AND {where_clause}
                    """,
                    *search_params,
                )
            else:
                # Empty search - return all
                rows = await db.fetch(
                    """
                    SELECT o.uid, o.display_name, o.level, o.parent_uid,
                           EXISTS(SELECT 1 FROM dhis2_org_unit_cache c
                                  WHERE c.connection_id = o.connection_id
                                  AND c.parent_uid = o.uid) as has_children
                    FROM dhis2_org_unit_cache o
                    WHERE o.connection_id = $1
                    ORDER BY o.level, o.display_name
                    LIMIT $2 OFFSET $3
                    """,
                    connection_id, page_size, offset,
                )
                total = await db.fetchval(
                    """
                    SELECT COUNT(*) FROM dhis2_org_unit_cache
                    WHERE connection_id = $1
                    """,
                    connection_id,
                )
        elif parent_id is not None:
            # Hierarchical mode - get children of specific parent
            if parent_id.upper() in ('NULL', 'ROOT', ''):
                # Get root level org units (parent_uid IS NULL)
                rows = await db.fetch(
                    """
                    SELECT o.uid, o.display_name, o.level, o.parent_uid,
                           EXISTS(SELECT 1 FROM dhis2_org_unit_cache c
                                  WHERE c.connection_id = o.connection_id
                                  AND c.parent_uid = o.uid) as has_children
                    FROM dhis2_org_unit_cache o
                    WHERE o.connection_id = $1
                      AND o.parent_uid IS NULL
                    ORDER BY o.display_name
                    LIMIT $2 OFFSET $3
                    """,
                    connection_id, page_size, offset,
                )
                total = await db.fetchval(
                    """
                    SELECT COUNT(*) FROM dhis2_org_unit_cache
                    WHERE connection_id = $1 AND parent_uid IS NULL
                    """,
                    connection_id,
                )
            else:
                # Get children of specific parent
                rows = await db.fetch(
                    """
                    SELECT o.uid, o.display_name, o.level, o.parent_uid,
                           EXISTS(SELECT 1 FROM dhis2_org_unit_cache c
                                  WHERE c.connection_id = o.connection_id
                                  AND c.parent_uid = o.uid) as has_children
                    FROM dhis2_org_unit_cache o
                    WHERE o.connection_id = $1
                      AND o.parent_uid = $2
                    ORDER BY o.display_name
                    LIMIT $3 OFFSET $4
                    """,
                    connection_id, parent_id, page_size, offset,
                )
                total = await db.fetchval(
                    """
                    SELECT COUNT(*) FROM dhis2_org_unit_cache
                    WHERE connection_id = $1 AND parent_uid = $2
                    """,
                    connection_id, parent_id,
                )
        elif level is not None:
            # Level filter mode
            rows = await db.fetch(
                """
                SELECT o.uid, o.display_name, o.level, o.parent_uid,
                       EXISTS(SELECT 1 FROM dhis2_org_unit_cache c
                              WHERE c.connection_id = o.connection_id
                              AND c.parent_uid = o.uid) as has_children
                FROM dhis2_org_unit_cache o
                WHERE o.connection_id = $1
                  AND o.level = $2
                ORDER BY o.display_name
                LIMIT $3 OFFSET $4
                """,
                connection_id, level, page_size, offset,
            )
            total = await db.fetchval(
                """
                SELECT COUNT(*) FROM dhis2_org_unit_cache
                WHERE connection_id = $1 AND level = $2
                """,
                connection_id, level,
            )
        else:
            # No filters - return all (default behavior, for backward compatibility)
            rows = await db.fetch(
                """
                SELECT o.uid, o.display_name, o.level, o.parent_uid,
                       EXISTS(SELECT 1 FROM dhis2_org_unit_cache c
                              WHERE c.connection_id = o.connection_id
                              AND c.parent_uid = o.uid) as has_children
                FROM dhis2_org_unit_cache o
                WHERE o.connection_id = $1
                ORDER BY o.level, o.display_name
                LIMIT $2 OFFSET $3
                """,
                connection_id, page_size, offset,
            )
            total = await db.fetchval(
                """
                SELECT COUNT(*) FROM dhis2_org_unit_cache
                WHERE connection_id = $1
                """,
                connection_id,
            )

    items = [
        MetadataOrgUnitItem(
            id=r["uid"],
            display_name=r["display_name"],
            level=r["level"],
            parent_id=r["parent_uid"],
            has_children=r["has_children"],
        )
        for r in rows
    ]

    return MetadataOrgUnitsOut(items=items, total=total or 0, page=page)


# ── Endpoint 4: Metadata — Data Elements ────────────────────────────────────


@router.get(
    "/connection/dhis2/{connection_id}/metadata/data-elements",
    response_model=MetadataDataElementsOut,
    summary="List cached DHIS2 data elements for a connection",
)
async def list_data_elements(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
    search: Optional[str] = Query(None, description="Filter by display name (ILIKE)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> MetadataDataElementsOut:
    await _get_active_connection(connection_id, user.org_id)

    pool = get_platform_db()
    offset = (page - 1) * page_size

    async with pool.acquire() as db:
        if search:
            # Tokenize search: split by comma or whitespace, filter empty strings
            import re
            search_terms = [
                term.strip()
                for term in re.split(r'[,\s]+', search)
                if term.strip()
            ]

            if search_terms:
                # Build fuzzy search conditions (handles singular/plural, etc.)
                conditions, search_params, param_idx = _build_fuzzy_search_conditions(
                    search_terms, connection_id
                )
                where_clause = " AND ".join(conditions)

                rows = await db.fetch(
                    f"""
                    SELECT uid, display_name, value_type
                    FROM dhis2_data_element_cache
                    WHERE connection_id = $1
                      AND {where_clause}
                    ORDER BY display_name
                    LIMIT ${param_idx} OFFSET ${param_idx + 1}
                    """,
                    *search_params, page_size, offset,
                )

                total = await db.fetchval(
                    f"""
                    SELECT COUNT(*) FROM dhis2_data_element_cache
                    WHERE connection_id = $1
                      AND {where_clause}
                    """,
                    *search_params,
                )
            else:
                # Empty search - return all
                rows = await db.fetch(
                    """
                    SELECT uid, display_name, value_type
                    FROM dhis2_data_element_cache
                    WHERE connection_id = $1
                    ORDER BY display_name
                    LIMIT $2 OFFSET $3
                    """,
                    connection_id, page_size, offset,
                )
                total = await db.fetchval(
                    """
                    SELECT COUNT(*) FROM dhis2_data_element_cache
                    WHERE connection_id = $1
                    """,
                    connection_id,
                )
        else:
            rows = await db.fetch(
                """
                SELECT uid, display_name, value_type
                FROM dhis2_data_element_cache
                WHERE connection_id = $1
                ORDER BY display_name
                LIMIT $2 OFFSET $3
                """,
                connection_id, page_size, offset,
            )
            total = await db.fetchval(
                """
                SELECT COUNT(*) FROM dhis2_data_element_cache
                WHERE connection_id = $1
                """,
                connection_id,
            )

    items = [
        MetadataDataElementItem(
            id=r["uid"],
            display_name=r["display_name"],
            value_type=r["value_type"],
        )
        for r in rows
    ]

    return MetadataDataElementsOut(items=items, total=total or 0, page=page)


# ── Endpoint 5: Metadata Cache Summary ──────────────────────────────────────


@router.get(
    "/connection/dhis2/{connection_id}/metadata/cache/summary",
    summary="Get metadata cache summary for a connection",
)
async def get_cache_summary(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
) -> Dict[str, Any]:
    """
    Get a summary of cached metadata for the connection.

    Useful for checking if metadata is available before making AI calls.
    Returns counts and last cached timestamp.
    """
    await _get_active_connection(connection_id, user.org_id)

    pool = get_platform_db()
    async with pool.acquire() as db:
        ind_count = await db.fetchval(
            "SELECT COUNT(*) FROM dhis2_indicator_cache WHERE connection_id = $1",
            connection_id,
        )
        de_count = await db.fetchval(
            "SELECT COUNT(*) FROM dhis2_data_element_cache WHERE connection_id = $1",
            connection_id,
        )
        ou_count = await db.fetchval(
            "SELECT COUNT(*) FROM dhis2_org_unit_cache WHERE connection_id = $1",
            connection_id,
        )
        cached_at = await db.fetchval(
            """
            SELECT MAX(cached_at) FROM (
                SELECT cached_at FROM dhis2_indicator_cache WHERE connection_id = $1
                UNION ALL
                SELECT cached_at FROM dhis2_data_element_cache WHERE connection_id = $1
                UNION ALL
                SELECT cached_at FROM dhis2_org_unit_cache WHERE connection_id = $1
            ) t
            """,
            connection_id,
        )

    return {
        "indicator_count": ind_count or 0,
        "data_element_count": de_count or 0,
        "org_unit_count": ou_count or 0,
        "cached_at": cached_at.isoformat() if cached_at else None,
    }


# ── Endpoint 6: Sample Metadata Names ───────────────────────────────────────


@router.get(
    "/connection/dhis2/{connection_id}/metadata/cache/sample",
    summary="Get sample metadata names for AI context injection",
)
async def get_sample_names(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
    type: str = Query(..., description="Type: indicators | data-elements | org-units"),
    limit: int = Query(30, ge=1, le=100, description="Number of samples to return"),
) -> Dict[str, Any]:
    """
    Get a random sample of metadata names for AI context injection.

    This endpoint provides sample indicator/data element/org unit names
    to include in the NLQ system prompt, helping the AI understand what
    data is available in this DHIS2 instance.

    **Example:**
    ```
    GET /connection/dhis2/{id}/metadata/cache/sample?type=indicators&limit=30
    ```

    **Returns:**
    ```json
    {
      "names": [
        "ANC 1st visit",
        "ANC 4th visit coverage",
        "Malaria cases confirmed"
      ],
      "count": 30
    }
    ```
    """
    await _get_active_connection(connection_id, user.org_id)

    # Normalize type parameter (accept both hyphens and underscores)
    type_normalized = type.replace("_", "-").lower()

    # Map type parameter to table name
    table_map = {
        "indicators": "dhis2_indicator_cache",
        "data-elements": "dhis2_data_element_cache",
        "org-units": "dhis2_org_unit_cache",
    }

    if type_normalized not in table_map:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid type '{type}'. Must be one of: indicators, data-elements (or data_elements), org-units (or org_units)",
        )

    table = table_map[type_normalized]

    pool = get_platform_db()
    async with pool.acquire() as db:
        # Get random sample using ORDER BY RANDOM()
        # Note: RANDOM() is not ideal for large tables but works fine for metadata
        rows = await db.fetch(
            f"""
            SELECT display_name
            FROM {table}
            WHERE connection_id = $1
            ORDER BY RANDOM()
            LIMIT $2
            """,
            connection_id,
            limit,
        )

    names = [r["display_name"] for r in rows]

    return {
        "names": names,
        "count": len(names),
        "type": type_normalized,
    }


# ── Models: Outlier Detection ───────────────────────────────────────────────


class OutlierDetectionIn(BaseModel):
    start_date: str = Field(..., description="Start date (YYYY-MM-DD)")
    end_date: str = Field(..., description="End date (YYYY-MM-DD)")
    ou: List[str] = Field(..., min_length=1, description="Org unit UIDs")
    algorithm: str = Field(default="Z_SCORE", description="Z_SCORE | MOD_Z_SCORE | MIN_MAX")
    threshold: float = Field(default=2.5, ge=0.1, le=10.0, description="Standard deviations threshold")
    ds: Optional[List[str]] = Field(None, description="Data set IDs (optional)")
    de: Optional[List[str]] = Field(None, description="Data element IDs (optional)")
    max_results: int = Field(default=500, ge=1, le=5000, description="Maximum outliers to return")


class OutlierValue(BaseModel):
    de: str = Field(..., description="Data element ID")
    de_name: Optional[str] = Field(None, description="Data element name")
    pe: str = Field(..., description="Period")
    ou: str = Field(..., description="Org unit ID")
    ou_name: Optional[str] = Field(None, description="Org unit name")
    value: float = Field(..., description="Actual value")
    mean: float = Field(..., description="Mean value")
    std_dev: float = Field(..., description="Standard deviation")
    z_score: float = Field(..., description="Z-score")
    modified_z_score: Optional[float] = Field(None, description="Modified Z-score (IQR-based)")
    lower_bound: Optional[float] = Field(None, description="Lower bound")
    upper_bound: Optional[float] = Field(None, description="Upper bound")
    followup: bool = Field(default=False, description="Flagged for follow-up")


class OutlierDetectionOut(BaseModel):
    success: bool
    outlier_values: List[OutlierValue] = []
    total: int = 0
    error: Optional[str] = None


# ── Models: Validation Rules ─────────────────────────────────────────────────


class ValidationRuleSide(BaseModel):
    expression: str
    description: Optional[str] = None


class ValidationRule(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    instruction: Optional[str] = None
    importance: Optional[str] = Field(None, description="HIGH | MEDIUM | LOW")
    left_side: ValidationRuleSide
    operator: str = Field(..., description="== | != | > | < | >= | <= | compulsory_pair | exclusive_pair")
    right_side: ValidationRuleSide


class ValidationRuleGroup(BaseModel):
    id: str
    name: str
    validation_rules: Optional[List[ValidationRule]] = None


class ValidationRuleGroupsOut(BaseModel):
    success: bool
    groups: List[ValidationRuleGroup] = []
    total: int = 0
    error: Optional[str] = None


class ValidationAnalysisIn(BaseModel):
    start_date: str = Field(..., description="Start date (YYYY-MM-DD)")
    end_date: str = Field(..., description="End date (YYYY-MM-DD)")
    ou: str = Field(..., description="Single org unit UID")
    vrg: Optional[List[str]] = Field(None, description="Validation rule group IDs (optional)")
    send_notifications: bool = Field(default=False, description="Send notifications for violations")
    persist: bool = Field(default=False, description="Persist results in DHIS2")


class ValidationViolation(BaseModel):
    validation_rule: ValidationRule
    period: str
    organisation_unit: str
    ou_name: Optional[str] = None
    left_side_value: float
    right_side_value: float
    attribute_option_combo: Optional[str] = None


class ValidationAnalysisOut(BaseModel):
    success: bool
    violations: List[ValidationViolation] = []
    total: int = 0
    error: Optional[str] = None


# ── Endpoint 4: Outlier Detection ───────────────────────────────────────────


@router.post(
    "/connection/dhis2/{connection_id}/outlier-detection",
    response_model=OutlierDetectionOut,
    summary="Execute outlier detection analysis against DHIS2",
)
async def detect_outliers(
    connection_id: str,
    body: OutlierDetectionIn,
    user: OrgUser = Depends(_require_dhis2_outliers),
    _: None = Depends(_require_platform_db),
) -> OutlierDetectionOut:
    """
    Detect statistical outliers in DHIS2 data using Z-score, Modified Z-score,
    or Min-Max algorithms.

    **Algorithms:**
    - `Z_SCORE`: Detects values more than N standard deviations from mean
    - `MOD_Z_SCORE`: Modified Z-score using median (more robust for skewed distributions)
    - `MIN_MAX`: Checks values outside configured min/max bounds

    **Threshold:** Typically 2.5 (98.8% confidence) or 3.0 (99.7% confidence)
    """
    await _get_active_connection(connection_id, user.org_id)

    analytics = Dhis2AnalyticsQuery()
    try:
        result = await analytics.detect_outliers(
            connection_id=connection_id,
            org_id=user.org_id,
            start_date=body.start_date,
            end_date=body.end_date,
            ou=body.ou,
            algorithm=body.algorithm,
            threshold=body.threshold,
            ds=body.ds,
            de=body.de,
            max_results=body.max_results,
        )
    finally:
        await analytics.close()

    if not result.get("success"):
        return OutlierDetectionOut(
            success=False,
            error=result.get("error", "Outlier detection failed"),
        )

    # Map DHIS2 response to our model
    outlier_values = []
    for item in result.get("outlierValues", []):
        outlier_values.append(
            OutlierValue(
                de=item.get("de", ""),
                de_name=item.get("deName"),
                pe=item.get("pe", ""),
                ou=item.get("ou", ""),
                ou_name=item.get("ouName"),
                value=item.get("value", 0.0),
                mean=item.get("mean", 0.0),
                std_dev=item.get("stdDev", 0.0),
                z_score=item.get("zScore", 0.0),
                modified_z_score=item.get("modifiedZScore"),
                lower_bound=item.get("lowerBound"),
                upper_bound=item.get("upperBound"),
                followup=item.get("followup", False),
            )
        )

    return OutlierDetectionOut(
        success=True,
        outlier_values=outlier_values,
        total=len(outlier_values),
    )


# ── Endpoint 5: Validation Rule Groups ──────────────────────────────────────


@router.get(
    "/connection/dhis2/{connection_id}/validation-rule-groups",
    response_model=ValidationRuleGroupsOut,
    summary="List validation rule groups from DHIS2",
)
async def get_validation_rule_groups(
    connection_id: str,
    user: OrgUser = Depends(_require_dhis2_lookup),
    _: None = Depends(_require_platform_db),
) -> ValidationRuleGroupsOut:
    """
    Fetch all validation rule groups configured in DHIS2, including
    their associated validation rules with formulas.
    """
    await _get_active_connection(connection_id, user.org_id)

    analytics = Dhis2AnalyticsQuery()
    try:
        result = await analytics.get_validation_rule_groups(
            connection_id=connection_id,
            org_id=user.org_id,
        )
    finally:
        await analytics.close()

    if not result.get("success"):
        return ValidationRuleGroupsOut(
            success=False,
            error=result.get("error", "Failed to fetch validation rule groups"),
        )

    # Map DHIS2 response to our model
    groups = []
    for group_data in result.get("validationRuleGroups", []):
        rules = []
        for rule_data in group_data.get("validationRules", []):
            rules.append(
                ValidationRule(
                    id=rule_data.get("id", ""),
                    name=rule_data.get("name", ""),
                    description=rule_data.get("description"),
                    instruction=rule_data.get("instruction"),
                    importance=rule_data.get("importance"),
                    left_side=ValidationRuleSide(
                        expression=rule_data.get("leftSide", {}).get("expression", ""),
                        description=rule_data.get("leftSide", {}).get("description"),
                    ),
                    operator=rule_data.get("operator", "=="),
                    right_side=ValidationRuleSide(
                        expression=rule_data.get("rightSide", {}).get("expression", ""),
                        description=rule_data.get("rightSide", {}).get("description"),
                    ),
                )
            )

        groups.append(
            ValidationRuleGroup(
                id=group_data.get("id", ""),
                name=group_data.get("name", ""),
                validation_rules=rules if rules else None,
            )
        )

    return ValidationRuleGroupsOut(
        success=True,
        groups=groups,
        total=len(groups),
    )


# ── Endpoint 6: Validation Analysis ──────────────────────────────────────────


@router.post(
    "/connection/dhis2/{connection_id}/validation-analysis",
    response_model=ValidationAnalysisOut,
    summary="Run validation rule analysis against DHIS2 data",
)
async def run_validation_analysis(
    connection_id: str,
    body: ValidationAnalysisIn,
    user: OrgUser = Depends(_require_dhis2_validation),
    _: None = Depends(_require_platform_db),
) -> ValidationAnalysisOut:
    """
    Execute validation rules against DHIS2 data and return violations.

    Validation rules check logical consistency (e.g., "reported cases ≤ tested samples").
    Each violation shows the actual left/right side values and the failed rule.
    """
    await _get_active_connection(connection_id, user.org_id)

    analytics = Dhis2AnalyticsQuery()
    try:
        result = await analytics.run_validation(
            connection_id=connection_id,
            org_id=user.org_id,
            start_date=body.start_date,
            end_date=body.end_date,
            ou=body.ou,
            vrg=body.vrg,
            send_notifications=body.send_notifications,
            persist=body.persist,
        )
    finally:
        await analytics.close()

    if not result.get("success"):
        return ValidationAnalysisOut(
            success=False,
            error=result.get("error", "Validation analysis failed"),
        )

    # Log the structure for debugging
    violations_data = result.get("violations", [])
    logger.debug(f"Processing {len(violations_data)} violations from DHIS2")

    # Map DHIS2 response to our model
    # DHIS2 returns flat structure with different field names:
    # - periodId (not period)
    # - organisationUnitId (not organisationUnit)
    # - organisationUnitDisplayName (not organisationUnitName)
    # - validationRuleId (not validationRule.id)
    # - validationRuleDescription (not validationRule.name)
    # - No leftSide/rightSide expressions in this API response

    # Collect unique validation rule IDs to fetch full details
    rule_ids = list(set(
        item.get("validationRuleId", "")
        for item in violations_data
        if item.get("validationRuleId")
    ))

    # Fetch full validation rule details (with expressions)
    validation_rules = {}
    if rule_ids:
        try:
            rules_result = await analytics.get_validation_rules_by_ids(
                connection_id=connection_id,
                org_id=user.org_id,
                rule_ids=rule_ids,
            )
            if rules_result.get("success"):
                validation_rules = rules_result.get("validationRules", {})
                logger.debug(f"Fetched {len(validation_rules)} validation rule details")
        except Exception as e:
            logger.warning(f"Failed to fetch validation rule details: {e}")

    violations = []
    for item in violations_data:
        # Extract fields using DHIS2's actual field names
        rule_id = item.get("validationRuleId", "")
        rule_description = item.get("validationRuleDescription", "")
        period_id = item.get("periodId", "")
        ou_uid = item.get("organisationUnitId", "")
        ou_name = item.get("organisationUnitDisplayName", "")
        operator = item.get("operator", "==")
        importance = item.get("importance", "MEDIUM")

        # Get full rule details if available
        rule_details = validation_rules.get(rule_id, {})
        rule_name = rule_details.get("name", rule_description)
        rule_instruction = rule_details.get("instruction")
        left_side_data = rule_details.get("leftSide", {})
        right_side_data = rule_details.get("rightSide", {})

        # Use description as the expression display value (human-readable)
        # Fallback to expression ID if description is not available
        left_expression_display = left_side_data.get("description") or left_side_data.get("expression", "")
        right_expression_display = right_side_data.get("description") or right_side_data.get("expression", "")

        violations.append(
            ValidationViolation(
                validation_rule=ValidationRule(
                    id=rule_id,
                    name=rule_name,
                    description=rule_description,
                    instruction=rule_instruction,
                    importance=importance,
                    left_side=ValidationRuleSide(
                        expression=left_expression_display,  # Show description, not ID
                        description=left_side_data.get("description"),
                    ),
                    operator=operator,
                    right_side=ValidationRuleSide(
                        expression=right_expression_display,  # Show description, not ID
                        description=right_side_data.get("description"),
                    ),
                ),
                period=period_id,
                organisation_unit=ou_uid,
                ou_name=ou_name,
                left_side_value=item.get("leftSideValue", 0.0),
                right_side_value=item.get("rightSideValue", 0.0),
                attribute_option_combo=item.get("attributeOptionComboId"),
            )
        )

    return ValidationAnalysisOut(
        success=True,
        violations=violations,
        total=len(violations),
    )
