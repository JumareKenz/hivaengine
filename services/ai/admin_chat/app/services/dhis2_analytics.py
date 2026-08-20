"""
DHIS2 Analytics Query Service — part of DHIS2 Intelligence.

Executes analytics queries against DHIS2 instances and returns aggregated data.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx
from urllib.parse import urlparse

from app.core.credential_crypto import get_crypto, _zero_bytes
from app.core.platform_db import get_platform_db


def _dhis2_base_url(url: str) -> str:
    """Return a clean base URL, stripping query strings and any /api/... path suffix."""
    parsed = urlparse(url)
    path = parsed.path
    if "/api/" in path:
        path = path[:path.index("/api/")]
    elif path.endswith("/api"):
        path = path[:-4]
    return f"{parsed.scheme}://{parsed.netloc}{path.rstrip('/')}"

logger = logging.getLogger("hiva.dhis2_analytics")

DEFAULT_TIMEOUT = 120  # seconds


class Dhis2AnalyticsQuery:
    """Service for executing analytics queries against DHIS2."""

    def __init__(self):
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        return self._client

    async def close(self):
        if self._client:
            await self._client.aclose()
            self._client = None

    async def get_connection_credentials(
        self, connection_id: str, org_id: str
    ) -> Optional[tuple]:
        """Get decrypted URL, username, password for a connection."""
        pool = get_platform_db()
        async with pool.acquire() as db:
            row = await db.fetchrow(
                """
                SELECT dhis2_url, username_encrypted, password_encrypted, encryption_key_id
                FROM dhis2_connections 
                WHERE id = $1 AND org_id = $2 AND status = 'active'
                """,
                connection_id, org_id,
            )

        if not row:
            return None

        crypto = get_crypto()
        dek = crypto.unwrap_dek(row["encryption_key_id"], org_id)
        try:
            username = crypto.decrypt_field(row["username_encrypted"], dek)
            password = crypto.decrypt_field(row["password_encrypted"], dek)
        finally:
            _zero_bytes(dek)

        return row["dhis2_url"], username, password

    async def query_analytics(
        self,
        connection_id: str,
        org_id: str,
        dx: List[str],  # data element/indicator UIDs or codes
        pe: List[str],  # periods (e.g., "2024Q1", "LAST_12_MONTHS")
        ou: List[str],  # org unit UIDs or "USER_ORGUNIT", "LEVEL-3"
        filters: Optional[List[str]] = None,
        skip_meta: bool = True,
        output_id_scheme: str = "UID",
        include_num_den: bool = False,
    ) -> Dict[str, Any]:
        """
        Execute an analytics query against DHIS2.

        Args:
            connection_id: The DHIS2 connection ID
            org_id: The organisation ID
            dx: List of data element/indicator IDs or codes
            pe: List of period identifiers
            ou: List of org unit identifiers
            filters: Optional filter dimensions
            skip_meta: Skip metadata in response (faster)
            output_id_scheme: Use UID, CODE, or NAME
            include_num_den: Include numerator/denominator columns (needed for data elements)

        Returns:
            Dict with success, data, metadata, error
        """
        creds = await self.get_connection_credentials(connection_id, org_id)
        if not creds:
            return {"success": False, "error": "Connection not found or not active"}

        dhis2_url, username, password = creds
        client = await self._get_client()
        base_url = _dhis2_base_url(dhis2_url)

        # Build query parameters.
        # DHIS2 analytics accepts repeated `dimension` and `filter` keys.
        # httpx encodes a list value as multiple query parameters with the
        # same name, which is the correct wire format.
        dimensions: List[str] = []
        if dx:
            dimensions.append("dx:" + ";".join(dx))
        if pe:
            dimensions.append("pe:" + ";".join(pe))
        if ou:
            dimensions.append("ou:" + ";".join(ou))

        filter_list: List[str] = []
        if filters:
            for f in filters:
                filter_list.append(f)

        params: Dict[str, Any] = {"dimension": dimensions}
        if filter_list:
            params["filter"] = filter_list
        if skip_meta:
            params["skipMeta"] = "true"
        if include_num_den:
            params["includeNumDen"] = "true"
        params["outputIdScheme"] = output_id_scheme

        # Make request
        url = f"{base_url}/api/analytics.json"

        try:
            resp = await client.get(
                url,
                params=params,
                auth=(username, password),
            )

            if resp.status_code == 401:
                return {"success": False, "error": "Authentication failed - check credentials"}
            if resp.status_code == 403:
                return {"success": False, "error": "Access denied - insufficient permissions"}
            if resp.status_code == 409:
                # Validation error
                error_data = resp.json()
                return {"success": False, "error": error_data.get("message", "Query validation failed")}
            if resp.status_code == 500:
                return {"success": False, "error": "DHIS2 server error"}

            resp.raise_for_status()
            data = resp.json()

            return {
                "success": True,
                "headers": data.get("headers", []),
                "rows": data.get("rows", []),
                "height": data.get("height", 0),
                "width": data.get("width", 0),
                "metadata": data.get("metaData", {}) if not skip_meta else {},
            }

        except httpx.TimeoutException:
            return {"success": False, "error": "Request timed out - try a smaller date range"}
        except httpx.HTTPStatusError as e:
            return {"success": False, "error": f"HTTP error: {e.response.status_code}"}
        except Exception as e:
            logger.error(f"Analytics query failed: {e}")
            return {"success": False, "error": str(e)}

    async def query_indicator_by_code(
        self,
        connection_id: str,
        org_id: str,
        indicator_codes: List[str],
        periods: List[str],
        org_units: List[str],
    ) -> Dict[str, Any]:
        """
        Query indicators by their CODE (more stable than UID).
        
        This uses CODE as input scheme so we can pass indicator codes directly.
        """
        creds = await self.get_connection_credentials(connection_id, org_id)
        if not creds:
            return {"success": False, "error": "Connection not found or not active"}

        dhis2_url, username, password = creds
        client = await self._get_client()
        base_url = _dhis2_base_url(dhis2_url)

        # Build query using CODE as input scheme
        dx_str = ";".join(indicator_codes)
        pe_str = ";".join(periods)
        ou_str = ";".join(org_units)

        url = f"{base_url}/api/analytics.json"

        try:
            resp = await client.get(
                url,
                params={
                    "dimension": [f"dx:{dx_str}", f"pe:{pe_str}", f"ou:{ou_str}"],
                    "inputIdScheme": "CODE",
                    "outputIdScheme": "CODE",
                    "skipMeta": "true",
                },
                auth=(username, password),
            )
            resp.raise_for_status()
            data = resp.json()

            return {
                "success": True,
                "rows": data.get("rows", []),
                "metadata": data.get("metaData", {}),
            }

        except Exception as e:
            logger.error(f"Query by code failed: {e}")
            return {"success": False, "error": str(e)}

    async def detect_outliers(
        self,
        connection_id: str,
        org_id: str,
        start_date: str,
        end_date: str,
        ou: List[str],
        algorithm: str = "Z_SCORE",
        threshold: float = 2.5,
        ds: Optional[List[str]] = None,
        de: Optional[List[str]] = None,
        max_results: int = 500,
    ) -> Dict[str, Any]:
        """
        Execute outlier detection against DHIS2.

        Args:
            connection_id: The DHIS2 connection ID
            org_id: The organisation ID
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)
            ou: List of org unit UIDs
            algorithm: Z_SCORE, MOD_Z_SCORE, or MIN_MAX
            threshold: Standard deviations threshold (e.g., 2.5)
            ds: Optional list of data set IDs
            de: Optional list of data element IDs
            max_results: Maximum number of outliers to return

        Returns:
            Dict with success, outlierValues, error
        """
        creds = await self.get_connection_credentials(connection_id, org_id)
        if not creds:
            return {"success": False, "error": "Connection not found or not active"}

        dhis2_url, username, password = creds
        client = await self._get_client()
        base_url = _dhis2_base_url(dhis2_url)

        # Build request body for DHIS2 outlier detection
        params = {
            "startDate": start_date,
            "endDate": end_date,
            "ou": ou,
            "algorithm": algorithm,
            "threshold": threshold,
            "maxResults": max_results,
            "orderBy": "ABSOLUTE_DEVIATION",
        }

        if ds:
            params["ds"] = ds
        if de:
            params["de"] = de

        url = f"{base_url}/api/outlierDetection"

        try:
            resp = await client.post(
                url,
                json=params,
                auth=(username, password),
            )

            if resp.status_code == 401:
                return {"success": False, "error": "Authentication failed - check credentials"}
            if resp.status_code == 403:
                return {"success": False, "error": "Access denied - insufficient permissions"}
            if resp.status_code == 409:
                error_data = resp.json()
                return {"success": False, "error": error_data.get("message", "Outlier detection validation failed")}

            resp.raise_for_status()
            data = resp.json()

            return {
                "success": True,
                "outlierValues": data.get("outlierValues", []),
            }

        except httpx.TimeoutException:
            return {"success": False, "error": "Request timed out - try a smaller date range"}
        except httpx.HTTPStatusError as e:
            return {"success": False, "error": f"HTTP error: {e.response.status_code}"}
        except Exception as e:
            logger.error(f"Outlier detection failed: {e}")
            return {"success": False, "error": str(e)}

    async def get_validation_rules_by_ids(
        self,
        connection_id: str,
        org_id: str,
        rule_ids: List[str],
    ) -> Dict[str, Any]:
        """
        Fetch validation rules by their IDs with full details.

        Returns:
            Dict with success, validationRules (dict mapping id -> rule details), error
        """
        if not rule_ids:
            return {"success": True, "validationRules": {}}

        creds = await self.get_connection_credentials(connection_id, org_id)
        if not creds:
            return {"success": False, "error": "Connection not found or not active"}

        dhis2_url, username, password = creds
        client = await self._get_client()
        base_url = _dhis2_base_url(dhis2_url)

        # Fetch validation rules by ID
        url = f"{base_url}/api/validationRules"
        params = {
            "filter": f"id:in:[{','.join(rule_ids)}]",
            "fields": "id,name,description,instruction,importance,leftSide[expression,description],operator,rightSide[expression,description]",
            "paging": "false",
        }

        try:
            resp = await client.get(
                url,
                params=params,
                auth=(username, password),
            )

            if resp.status_code == 401:
                return {"success": False, "error": "Authentication failed - check credentials"}
            if resp.status_code == 403:
                return {"success": False, "error": "Access denied - insufficient permissions"}

            resp.raise_for_status()
            data = resp.json()

            # Log the validation rules response (debug-only: this is a normal
            # success path, not an error condition — see Milestone 13 in
            # /root/.claude/plans/splendid-conjuring-dream.md)
            import json
            logger.debug(f"=== VALIDATION RULES API RESPONSE ===")
            logger.debug(f"Fetched {len(data.get('validationRules', []))} validation rules")
            if data.get("validationRules"):
                sample = data["validationRules"][0]
                logger.debug(f"Sample rule keys: {list(sample.keys())}")
                logger.debug(f"Sample rule full: {json.dumps(sample, indent=2)[:1500]}")

            # Convert list to dict keyed by rule ID
            rules_dict = {
                rule["id"]: rule
                for rule in data.get("validationRules", [])
            }

            return {
                "success": True,
                "validationRules": rules_dict,
            }

        except httpx.TimeoutException:
            return {"success": False, "error": "Request timed out"}
        except httpx.HTTPStatusError as e:
            return {"success": False, "error": f"HTTP error: {e.response.status_code}"}
        except Exception as e:
            logger.error(f"Fetch validation rules failed: {e}")
            return {"success": False, "error": str(e)}

    async def get_validation_rule_groups(
        self,
        connection_id: str,
        org_id: str,
    ) -> Dict[str, Any]:
        """
        Fetch validation rule groups from DHIS2.

        Returns:
            Dict with success, validationRuleGroups, error
        """
        creds = await self.get_connection_credentials(connection_id, org_id)
        if not creds:
            return {"success": False, "error": "Connection not found or not active"}

        dhis2_url, username, password = creds
        client = await self._get_client()
        base_url = _dhis2_base_url(dhis2_url)

        url = f"{base_url}/api/validationRuleGroups"
        params = {
            "fields": "id,name,validationRules[id,name,description,instruction,importance,leftSide[expression,description],operator,rightSide[expression,description]]",
            "paging": "false",
        }

        try:
            resp = await client.get(
                url,
                params=params,
                auth=(username, password),
            )

            if resp.status_code == 401:
                return {"success": False, "error": "Authentication failed - check credentials"}
            if resp.status_code == 403:
                return {"success": False, "error": "Access denied - insufficient permissions"}

            resp.raise_for_status()
            data = resp.json()

            return {
                "success": True,
                "validationRuleGroups": data.get("validationRuleGroups", []),
            }

        except httpx.TimeoutException:
            return {"success": False, "error": "Request timed out"}
        except httpx.HTTPStatusError as e:
            return {"success": False, "error": f"HTTP error: {e.response.status_code}"}
        except Exception as e:
            logger.error(f"Fetch validation rule groups failed: {e}")
            return {"success": False, "error": str(e)}

    async def run_validation(
        self,
        connection_id: str,
        org_id: str,
        start_date: str,
        end_date: str,
        ou: str,
        vrg: Optional[List[str]] = None,
        send_notifications: bool = False,
        persist: bool = False,
    ) -> Dict[str, Any]:
        """
        Run validation rule analysis against DHIS2.

        Args:
            connection_id: The DHIS2 connection ID
            org_id: The organisation ID
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)
            ou: Single org unit UID
            vrg: Optional list of validation rule group IDs
            send_notifications: Send notifications for violations
            persist: Persist results in DHIS2

        Returns:
            Dict with success, violations, error
        """
        creds = await self.get_connection_credentials(connection_id, org_id)
        if not creds:
            return {"success": False, "error": "Connection not found or not active"}

        dhis2_url, username, password = creds
        client = await self._get_client()
        base_url = _dhis2_base_url(dhis2_url)

        # Build request parameters
        params = {
            "startDate": start_date,
            "endDate": end_date,
            "ou": ou,
            "sendNotifications": send_notifications,
            "persist": persist,
        }

        if vrg:
            params["vrg"] = vrg

        url = f"{base_url}/api/dataAnalysis/validationRules"

        try:
            resp = await client.post(
                url,
                json=params,
                auth=(username, password),
            )

            if resp.status_code == 401:
                return {"success": False, "error": "Authentication failed - check credentials"}
            if resp.status_code == 403:
                return {"success": False, "error": "Access denied - insufficient permissions"}
            if resp.status_code == 409:
                error_data = resp.json()
                return {"success": False, "error": error_data.get("message", "Validation analysis failed")}

            resp.raise_for_status()
            data = resp.json()

            # Log the raw response for debugging (debug-only: this is a normal
            # success path, not an error condition — see Milestone 13 in
            # /root/.claude/plans/splendid-conjuring-dream.md)
            import json
            logger.debug(f"=== DHIS2 VALIDATION RAW RESPONSE ===")
            logger.debug(f"Response type: {type(data)}")
            logger.debug(f"Response keys: {data.keys() if isinstance(data, dict) else 'not a dict'}")
            logger.debug(f"Full response (first 2000 chars): {json.dumps(data, indent=2)[:2000]}")

            # DHIS2 returns {"validationRuleViolations": [...]} structure
            # Extract the violations array from the wrapper
            if isinstance(data, dict) and "validationRuleViolations" in data:
                violations = data.get("validationRuleViolations", [])
                logger.debug(f"Extracted {len(violations)} violations from validationRuleViolations wrapper")
            elif isinstance(data, list):
                # Fallback: if response is already a list, use it directly
                violations = data
                logger.debug(f"Using {len(violations)} violations from direct list response")
            else:
                violations = []
                # This one IS a genuine anomaly (DHIS2 returned neither the documented
                # wrapper nor a bare list) — kept at warning, not demoted with the rest.
                logger.warning(f"Unexpected validation response format: {type(data)}")

            # Log first few violations with ALL their keys
            if violations:
                for i, v in enumerate(violations[:3]):
                    if isinstance(v, dict):
                        logger.debug(f"Violation {i} keys: {list(v.keys())}")
                        logger.debug(f"Violation {i} full data: {json.dumps(v, indent=2)[:500]}")

            return {
                "success": True,
                "violations": violations,
            }

        except httpx.TimeoutException:
            return {"success": False, "error": "Request timed out - try a smaller date range"}
        except httpx.HTTPStatusError as e:
            return {"success": False, "error": f"HTTP error: {e.response.status_code}"}
        except Exception as e:
            logger.error(f"Validation analysis failed: {e}")
            return {"success": False, "error": str(e)}


# Singleton instance
_analytics_service: Optional[Dhis2AnalyticsQuery] = None


def get_dhis2_analytics() -> Dhis2AnalyticsQuery:
    global _analytics_service
    if _analytics_service is None:
        _analytics_service = Dhis2AnalyticsQuery()
    return _analytics_service