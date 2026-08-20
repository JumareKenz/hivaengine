"""
DHIS2 Metadata Cache Service — part of DHIS2 Intelligence.

Fetches and caches DHIS2 metadata (indicators, data elements, organisation units)
to enable dropdown selection in the HIVA Portal and reduce payload size when
querying analytics.

Tables created:
- dhis2_indicator_cache: cached indicator definitions
- dhis2_data_element_cache: cached data element definitions  
- dhis2_org_unit_cache: cached organisation unit hierarchy
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from urllib.parse import urlparse

from app.core.platform_db import get_platform_db, is_platform_db_available

logger = logging.getLogger("hiva.dhis2_metadata_cache")

PAGE_SIZE = 500


class Dhis2MetadataCache:
    """Service for caching DHIS2 metadata locally."""

    def __init__(self):
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30)
        return self._client

    async def close(self):
        if self._client:
            await self._client.aclose()
            self._client = None

    async def fetch_and_cache_metadata(
        self,
        dhis2_url: str,
        username: str,
        password: str,
        connection_id: str,
    ) -> Dict[str, Any]:
        """
        Fetch all metadata from DHIS2 and cache locally.
        
        Returns a summary of what was cached.
        """
        if not is_platform_db_available():
            return {"success": False, "error": "Platform DB not available"}

        client = await self._get_client()
        auth = (username, password)
        # Strip any /api/... suffix so we always have a clean base URL
        parsed = urlparse(dhis2_url)
        path = parsed.path
        if "/api/" in path:
            path = path[:path.index("/api/")]
        elif path.endswith("/api"):
            path = path[:-4]
        base_url = f"{parsed.scheme}://{parsed.netloc}{path.rstrip('/')}"

        results = {
            "success": True,
            "indicators": 0,
            "data_elements": 0,
            "org_units": 0,
            "errors": [],
        }

        # Fetch indicators
        try:
            count = await self._fetch_indicators(client, base_url, auth, connection_id)
            results["indicators"] = count
        except Exception as e:
            logger.error(f"Failed to fetch indicators for {connection_id}: {e}")
            results["errors"].append("Could not fetch indicators from DHIS2. Check that the server is reachable and credentials are valid.")

        # Fetch data elements
        try:
            count = await self._fetch_data_elements(client, base_url, auth, connection_id)
            results["data_elements"] = count
        except Exception as e:
            logger.error(f"Failed to fetch data elements for {connection_id}: {e}")
            results["errors"].append("Could not fetch data elements from DHIS2. Check that the server is reachable and credentials are valid.")

        # Fetch organisation units
        try:
            count = await self._fetch_org_units(client, base_url, auth, connection_id)
            results["org_units"] = count
        except Exception as e:
            logger.error(f"Failed to fetch org units for {connection_id}: {e}")
            results["errors"].append("Could not fetch organisation units from DHIS2. Check that the server is reachable and credentials are valid.")

        if results["errors"]:
            results["success"] = False

        return results

    async def _fetch_indicators(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        auth: tuple,
        connection_id: str,
    ) -> int:
        """Fetch indicators and cache them."""
        indicators = []
        page = 1

        while True:
            url = f"{base_url}/api/indicators.json"
            resp = await client.get(
                url,
                params={
                    "fields": "id,code,displayName,shortName,description,numerator,denominator,annualized",
                    "paging": "true",
                    "page": page,
                    "pageSize": PAGE_SIZE,
                },
                auth=auth,
            )
            resp.raise_for_status()
            data = resp.json()
            page_indicators = data.get("indicators", [])
            if not page_indicators:
                break
            indicators.extend(page_indicators)
            page += 1

        # Store in cache
        pool = get_platform_db()
        now = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            # Clear old cache for this connection
            await db.execute(
                "DELETE FROM dhis2_indicator_cache WHERE connection_id = $1",
                connection_id,
            )
            # Insert new data
            for ind in indicators:
                await db.execute(
                    """
                    INSERT INTO dhis2_indicator_cache 
                        (connection_id, uid, code, display_name, short_name, description, 
                         numerator, denominator, annualized, cached_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                    """,
                    connection_id,
                    ind.get("id"),
                    ind.get("code"),
                    ind.get("displayName"),
                    ind.get("shortName"),
                    ind.get("description"),
                    ind.get("numerator"),
                    ind.get("denominator"),
                    ind.get("annualized", False),
                    now,
                )

        logger.info(f"Cached {len(indicators)} indicators for connection {connection_id}")
        return len(indicators)

    async def _fetch_data_elements(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        auth: tuple,
        connection_id: str,
    ) -> int:
        """Fetch data elements and cache them."""
        data_elements = []
        page = 1

        while True:
            url = f"{base_url}/api/dataElements.json"
            resp = await client.get(
                url,
                params={
                    "fields": "id,code,displayName,shortName,description,valueType,aggregationType",
                    "paging": "true",
                    "page": page,
                    "pageSize": PAGE_SIZE,
                },
                auth=auth,
            )
            resp.raise_for_status()
            data = resp.json()
            page_de = data.get("dataElements", [])
            if not page_de:
                break
            data_elements.extend(page_de)
            page += 1

        # Store in cache
        pool = get_platform_db()
        now = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            await db.execute(
                "DELETE FROM dhis2_data_element_cache WHERE connection_id = $1",
                connection_id,
            )
            for de in data_elements:
                await db.execute(
                    """
                    INSERT INTO dhis2_data_element_cache 
                        (connection_id, uid, code, display_name, short_name, description, 
                         value_type, aggregation_type, cached_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                    """,
                    connection_id,
                    de.get("id"),
                    de.get("code"),
                    de.get("displayName"),
                    de.get("shortName"),
                    de.get("description"),
                    de.get("valueType"),
                    de.get("aggregationType"),
                    now,
                )

        logger.info(f"Cached {len(data_elements)} data elements for connection {connection_id}")
        return len(data_elements)

    async def _fetch_org_units(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        auth: tuple,
        connection_id: str,
    ) -> int:
        """Fetch organisation units and cache them."""
        org_units = []
        page = 1

        while True:
            url = f"{base_url}/api/organisationUnits.json"
            resp = await client.get(
                url,
                params={
                    "fields": "id,code,displayName,shortName,level,parent[id]",
                    "paging": "true",
                    "page": page,
                    "pageSize": PAGE_SIZE,
                },
                auth=auth,
            )
            resp.raise_for_status()
            data = resp.json()
            page_ou = data.get("organisationUnits", [])
            if not page_ou:
                break
            org_units.extend(page_ou)
            page += 1

        # Store in cache
        pool = get_platform_db()
        now = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            await db.execute(
                "DELETE FROM dhis2_org_unit_cache WHERE connection_id = $1",
                connection_id,
            )
            for ou in org_units:
                parent_id = None
                if ou.get("parent"):
                    parent_id = ou["parent"].get("id")
                await db.execute(
                    """
                    INSERT INTO dhis2_org_unit_cache 
                        (connection_id, uid, code, display_name, short_name, level, 
                         parent_uid, cached_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    """,
                    connection_id,
                    ou.get("id"),
                    ou.get("code"),
                    ou.get("displayName"),
                    ou.get("shortName"),
                    ou.get("level"),
                    parent_id,
                    now,
                )

        logger.info(f"Cached {len(org_units)} org units for connection {connection_id}")
        return len(org_units)

    async def get_indicators(
        self, connection_id: str, search: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Get cached indicators, optionally filtered by search term."""
        if not is_platform_db_available():
            return []

        pool = get_platform_db()
        async with pool.acquire() as db:
            if search:
                # Multi-word search: split search term and match each word
                words = search.lower().split()
                if len(words) > 1:
                    # Build query with AND conditions for each word
                    conditions = ["connection_id = $1"]
                    params = [connection_id]
                    for i, word in enumerate(words[:5], start=2):  # Limit to 5 words
                        conditions.append(f"display_name ILIKE ${i}")
                        params.append(f"%{word}%")

                    query = f"""
                        SELECT * FROM dhis2_indicator_cache
                        WHERE {' AND '.join(conditions)}
                        ORDER BY display_name
                        LIMIT ${len(params) + 1}
                    """
                    params.append(limit)
                    rows = await db.fetch(query, *params)
                else:
                    # Single word search (original behavior)
                    search_pattern = f"%{search}%"
                    rows = await db.fetch(
                        """
                        SELECT * FROM dhis2_indicator_cache
                        WHERE connection_id = $1
                          AND (display_name ILIKE $2 OR code ILIKE $2)
                        ORDER BY display_name
                        LIMIT $3
                        """,
                        connection_id, search_pattern, limit,
                    )
            else:
                rows = await db.fetch(
                    """
                    SELECT * FROM dhis2_indicator_cache
                    WHERE connection_id = $1
                    ORDER BY display_name
                    LIMIT $2
                    """,
                    connection_id, limit,
                )

        return [dict(r) for r in rows]

    async def get_data_elements(
        self, connection_id: str, search: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Get cached data elements, optionally filtered by search term."""
        if not is_platform_db_available():
            return []

        pool = get_platform_db()
        async with pool.acquire() as db:
            if search:
                # Multi-word search: split search term and match each word
                words = search.lower().split()
                if len(words) > 1:
                    # Build query with AND conditions for each word
                    conditions = ["connection_id = $1"]
                    params = [connection_id]
                    for i, word in enumerate(words[:5], start=2):  # Limit to 5 words
                        conditions.append(f"display_name ILIKE ${i}")
                        params.append(f"%{word}%")

                    query = f"""
                        SELECT * FROM dhis2_data_element_cache
                        WHERE {' AND '.join(conditions)}
                        ORDER BY display_name
                        LIMIT ${len(params) + 1}
                    """
                    params.append(limit)
                    rows = await db.fetch(query, *params)
                else:
                    # Single word search (original behavior)
                    search_pattern = f"%{search}%"
                    rows = await db.fetch(
                        """
                        SELECT * FROM dhis2_data_element_cache
                        WHERE connection_id = $1
                          AND (display_name ILIKE $2 OR code ILIKE $2)
                        ORDER BY display_name
                        LIMIT $3
                        """,
                        connection_id, search_pattern, limit,
                    )
            else:
                rows = await db.fetch(
                    """
                    SELECT * FROM dhis2_data_element_cache
                    WHERE connection_id = $1
                    ORDER BY display_name
                    LIMIT $2
                    """,
                    connection_id, limit,
                )

        return [dict(r) for r in rows]

    async def get_org_units(
        self, connection_id: str, search: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Get cached org units, optionally filtered by search term."""
        if not is_platform_db_available():
            return []

        pool = get_platform_db()
        async with pool.acquire() as db:
            if search:
                search_pattern = f"%{search}%"
                rows = await db.fetch(
                    """
                    SELECT * FROM dhis2_org_unit_cache
                    WHERE connection_id = $1 
                      AND (display_name ILIKE $2 OR code ILIKE $2)
                    ORDER BY level, display_name
                    LIMIT $3
                    """,
                    connection_id, search_pattern, limit,
                )
            else:
                rows = await db.fetch(
                    """
                    SELECT * FROM dhis2_org_unit_cache
                    WHERE connection_id = $1
                    ORDER BY level, display_name
                    LIMIT $2
                    """,
                    connection_id, limit,
                )

        return [dict(r) for r in rows]

    async def get_org_unit_by_uid(
        self, connection_id: str, uid: str
    ) -> List[Dict[str, Any]]:
        """Get org unit by UID from cache."""
        if not is_platform_db_available():
            return []

        pool = get_platform_db()
        async with pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT * FROM dhis2_org_unit_cache
                WHERE connection_id = $1 AND uid = $2
                LIMIT 1
                """,
                connection_id, uid,
            )

        return [dict(r) for r in rows]

    async def search_org_units(
        self, connection_id: str, search: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Search org units by name or code. Alias for get_org_units with search."""
        return await self.get_org_units(connection_id, search, limit)

    async def search_indicators(
        self, connection_id: str, search: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Search indicators by name or code. Alias for get_indicators with search."""
        return await self.get_indicators(connection_id, search, limit)

    async def search_data_elements(
        self, connection_id: str, search: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Search data elements by name or code. Alias for get_data_elements with search."""
        return await self.get_data_elements(connection_id, search, limit)


# Singleton instance
_metadata_cache: Optional[Dhis2MetadataCache] = None


def get_dhis2_metadata_cache() -> Dhis2MetadataCache:
    global _metadata_cache
    if _metadata_cache is None:
        _metadata_cache = Dhis2MetadataCache()
    return _metadata_cache