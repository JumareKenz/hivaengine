"""
DHIS2 metadata seeder — part of DHIS2 Intelligence.

After a DHIS2 PostgreSQL connection is onboarded, this module enriches
Schema Sage with human-readable UID→displayName mappings fetched from
the DHIS2 REST API.

DHIS2 stores analytical data as opaque UIDs (e.g. 'fbfJHSPpUQD').  Without
this seeder, NL queries like "show ANC visits" can't resolve to the right
data-element UID.  By inserting a glossary entry per element/indicator/org-unit,
the Schema Sage wizard can map natural-language terms to UIDs directly.

Fails closed: if the DHIS2 API is unreachable or returns unexpected data,
a warning is logged and the function returns without raising.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


def _dhis2_base_url(url: str) -> str:
    """Return a clean base URL, stripping query strings and any /api/... path suffix."""
    parsed = urlparse(url)
    path = parsed.path
    if "/api/" in path:
        path = path[:path.index("/api/")]
    elif path.endswith("/api"):
        path = path[:-4]
    return f"{parsed.scheme}://{parsed.netloc}{path.rstrip('/')}"

logger = logging.getLogger("hiva.dhis2_metadata")

_PAGE_SIZE = 500
_DHIS2_ENDPOINTS = [
    ("dataElements",       "Data element"),
    ("indicators",         "Indicator"),
    ("organisationUnits",  "Organisation unit"),
]


async def _fetch_page(
    client,
    base_url: str,
    endpoint: str,
    page: int,
) -> List[Dict[str, Any]]:
    url = f"{_dhis2_base_url(base_url)}/api/{endpoint}.json"
    resp = await client.get(
        url,
        params={
            "fields": "id,displayName,shortName,description",
            "paging": "true",
            "page": page,
            "pageSize": _PAGE_SIZE,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json().get(endpoint, [])


async def seed_dhis2_metadata(
    *,
    connection_id: str,
    org_id: str,
    dhis2_api_url: str,
    username: str,
    password: str,
    platform_pool,
) -> None:
    """
    Fetch DHIS2 metadata and upsert into sage_semantic_mappings as glossary
    entries so the NL engine can resolve UIDs to human-readable names.

    Each data element / indicator / org-unit becomes a ColumnMapEntry-style
    glossary row keyed by its DHIS2 UID.  The physical_table is set to
    '__dhis2_metadata__' to distinguish these virtual entries from real columns.
    """
    try:
        import httpx
    except ImportError:
        logger.warning("httpx not installed — skipping DHIS2 metadata seeding")
        return

    try:
        async with httpx.AsyncClient(auth=(username, password)) as client:
            for endpoint, label in _DHIS2_ENDPOINTS:
                page = 1
                while True:
                    try:
                        items = await _fetch_page(client, dhis2_api_url, endpoint, page)
                    except Exception as exc:
                        logger.warning(
                            "DHIS2 %s page %d fetch failed (conn=%s): %s",
                            endpoint, page, connection_id, exc,
                        )
                        break

                    if not items:
                        break

                    await _upsert_glossary_entries(
                        items, label, connection_id, org_id, platform_pool
                    )

                    if len(items) < _PAGE_SIZE:
                        break
                    page += 1

        logger.info("DHIS2 metadata seeding complete for conn=%s", connection_id)

    except Exception as exc:
        logger.warning(
            "DHIS2 metadata seeding failed for conn=%s: %s", connection_id, exc
        )


async def _upsert_glossary_entries(
    items: List[Dict[str, Any]],
    label: str,
    connection_id: str,
    org_id: str,
    platform_pool,
) -> None:
    """
    Persist DHIS2 UID→name pairs into sage_semantic_mappings.
    Uses INSERT … ON CONFLICT DO UPDATE so re-runs are idempotent.
    """
    import json
    import uuid
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()

    try:
        async with platform_pool.acquire() as db:
            for item in items:
                uid = item.get("id", "")
                display_name = item.get("displayName") or item.get("shortName") or uid
                description = item.get("description") or f"{label}: {display_name}"

                entry = {
                    "physical_column": uid,
                    "logical_name": display_name,
                    "business_label": display_name,
                    "description": description,
                    "data_type": "text",
                    "is_pii": False,
                    "is_metric": label in ("Data element", "Indicator"),
                    "confidence_score": 1.0,
                    "needs_review": False,
                }

                await db.execute(
                    """
                    INSERT INTO sage_semantic_mappings
                        (id, connection_id, org_id, physical_table, column_mappings,
                         logical_entity, description, domain_tags, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $9)
                    ON CONFLICT (connection_id, physical_table) DO UPDATE
                        SET column_mappings = EXCLUDED.column_mappings,
                            description     = EXCLUDED.description,
                            updated_at      = EXCLUDED.updated_at
                    """,
                    str(uuid.uuid4()),
                    connection_id,
                    org_id,
                    "__dhis2_metadata__",
                    json.dumps([entry]),
                    display_name,
                    description,
                    json.dumps([label.lower().replace(" ", "_")]),
                    now,
                )
    except Exception as exc:
        logger.warning(
            "DHIS2 glossary upsert failed for conn=%s: %s", connection_id, exc
        )
