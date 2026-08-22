"""
Data loader for claims vetting.

All database queries for the vetting service live here.
Fetches claim, enrollee, tariff, and drug data in minimal round-trips.
"""

import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from .stats_loader import VettingStatsLoader

logger = logging.getLogger(__name__)


# SQL Query Constants
# Updated for actual HIP MySQL schema (2026-06-16)

SQL_FETCH_CLAIM_HEADER = """
SELECT
    COALESCE(claim_unique_id, authorization_code, CAST(id AS CHAR)) as claim_id,
    client_name as enrollee_id,
    created_at as claim_date,
    seen_date as service_date,
    total_cost as total_amount,
    status,
    provider_id,
    diagnosis,
    authorization_code,
    agency_id,
    id
FROM claims
WHERE claim_unique_id = %(claim_id)s
   OR authorization_code = %(claim_id)s
   OR id = %(claim_id)s
LIMIT 1
"""

SQL_FETCH_CLAIM_LINES = """
SELECT
    cs.id as line_id,
    cs.claims_id,
    cs.services_id as service_code,
    cs.drugs_id as drug_code,
    cs.cost as unit_price,
    1 as quantity,
    cs.dose as dosage,
    cs.frequency,
    cs.days as days_supply,
    cs.vetted_price,
    cs.verified_price,
    cs.cost as line_total
FROM claims_services cs
INNER JOIN claims c ON cs.claims_id = c.id
WHERE c.claim_unique_id = %(claim_id)s
   OR c.authorization_code = %(claim_id)s
   OR c.id = %(claim_id)s
ORDER BY cs.id
"""

SQL_LIST_RECENT_CLAIMS = """
SELECT
    COALESCE(claim_unique_id, authorization_code, CAST(id AS CHAR)) as claim_id,
    created_at,
    status,
    total_cost as total_amount
FROM claims
WHERE agency_id = %(agency_id)s
  AND created_at >= %(since)s
ORDER BY created_at DESC
LIMIT %(limit)s
"""

# Used for an org with no hip_agency_id set — i.e. a dedicated, single-tenant claims database
# (the common self-service case via app/core/hip_pool_manager.py), where every row already
# belongs to that org, so no agency filter applies. An org whose designated database DOES
# co-mingle multiple agencies (like the shared Hayok Medicare database) always sets
# hip_agency_id and uses SQL_LIST_RECENT_CLAIMS below instead — regardless of whether that
# database is reached via the legacy global pool or a registered per-org connection.
SQL_LIST_RECENT_CLAIMS_ALL_AGENCIES = """
SELECT
    COALESCE(claim_unique_id, authorization_code, CAST(id AS CHAR)) as claim_id,
    created_at,
    status,
    total_cost as total_amount
FROM claims
WHERE created_at >= %(since)s
ORDER BY created_at DESC
LIMIT %(limit)s
"""

SQL_FETCH_ENROLLEE = """
SELECT
    u.id as enrollee_id,
    u.id as member_id,
    CASE
        WHEN u.deleted_at IS NULL THEN 'active'
        ELSE 'inactive'
    END as status,
    u.created_at as enrollment_date,
    u.deleted_at as termination_date,
    0 as is_dependant,
    'SELF' as relationship,
    'active' as dependant_status
FROM users u
WHERE u.id = %(enrollee_id)s
LIMIT 1
"""

SQL_FETCH_PLAN = """
SELECT
    p.id as plan_id,
    p.plan_name,
    p.plan_name as benefit_package,
    NULL as coverage_rules,
    NULL as covered_services
FROM plans p
WHERE p.id = %(plan_id)s
LIMIT 1
"""

# Parameterized query — placeholders will be replaced at runtime
SQL_FETCH_TARIFFS = """
SELECT
    s.id as service_code,
    s.description as service_name,
    s.price as approved_price,
    s.created_at as effective_date,
    NULL as expiry_date
FROM services s
WHERE s.id IN ({placeholders})
  AND s.agency_id = %(agency_id)s
ORDER BY s.created_at DESC
"""

SQL_FETCH_DRUGS = """
SELECT
    d.id as drug_code,
    d.drug_name,
    0 as is_generic,
    0 as requires_prior_auth,
    0 as requires_authorization,
    NULL as restrictions,
    NULL as restriction_reason,
    dc.category_name as drug_class,
    NULL as therapeutic_class,
    0 as generic_available,
    NULL as generic_alternative,
    NULL as max_daily_dose
FROM drugs d
LEFT JOIN drug_categories dc ON d.category_id = dc.id
WHERE d.id IN ({placeholders})
  AND d.agency_id = %(agency_id)s
"""


class VettingDataLoader:
    """
    Loads all data required for vetting a claim.

    Takes an already-acquired aiomysql connection — resolved per-org by
    app/core/hip_pool_manager.py's HipPoolManager (or, for the one legacy-linked org, by
    app/core/hip_connection.py's single shared pool) — rather than managing connections itself.
    All queries are async and read-only.
    """

    def __init__(self):
        """Initialize data loader with stats loader."""
        self.stats_loader = VettingStatsLoader()

    async def load_claim_data(
        self,
        claim_id: str,
        connection: Any,  # Database connection from ConnectionManager
        expected_agency_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Fetch all data needed to vet a claim.

        Args:
            claim_id: Claim identifier
            connection: Database connection (from DynamicConnectionManager)
            expected_agency_id: the requesting org's Organization.hip_agency_id, when set. The
                claim lookup below matches purely on claim_id/authorization_code/id, with no
                agency scoping in the SQL itself — fine for an org with its own dedicated,
                single-tenant connection (nothing else could match), but a real gap for an org
                sharing a multi-agency database (e.g. Hayok Medicare): without this check, any
                org holding a valid vetting-scoped key could vet another agency's claim just by
                knowing its claim_id. Pass None (the default) only when the org has no
                hip_agency_id — i.e. its connection is known to be single-tenant.

        Returns:
            Dictionary containing:
                - claim: Claim header
                - service_lines: List of line items
                - enrollee: Enrollee record
                - plan: Benefit plan (if found)
                - tariffs: Map of service_code -> tariff data
                - drugs: Map of drug_code -> drug data

        Raises:
            PlatformError (404): If the claim does not exist, OR exists but belongs to a
                different agency than expected_agency_id — deliberately the same error and
                status in both cases, so a caller can't distinguish "no such claim" from
                "that's someone else's claim" and enumerate valid claim_ids across agencies.
        """
        # Step 1: Fetch claim header
        claim = await self._fetch_one(connection, SQL_FETCH_CLAIM_HEADER, {"claim_id": claim_id})

        if not claim:
            from app.core.exceptions import PlatformError
            raise PlatformError(f"Claim {claim_id} not found", status_code=404)

        # Extract agency_id for filtering tariffs and drugs
        agency_id = claim.get("agency_id")

        if expected_agency_id is not None and agency_id != expected_agency_id:
            from app.core.exceptions import PlatformError
            logger.warning(
                f"Claim {claim_id} belongs to agency {agency_id}, "
                f"not the requesting org's agency {expected_agency_id} — refusing"
            )
            raise PlatformError(f"Claim {claim_id} not found", status_code=404)
        if not agency_id:
            logger.warning(f"Claim {claim_id} has no agency_id - tariff/drug lookups may be incorrect")

        logger.info(f"Loaded claim {claim_id}, enrollee {claim.get('enrollee_id')}, agency {agency_id}")

        # Step 2: Fetch service lines
        service_lines = await self._fetch_all(connection, SQL_FETCH_CLAIM_LINES, {"claim_id": claim_id})

        logger.info(f"Loaded {len(service_lines)} service lines for claim {claim_id}")

        # Step 3: Fetch enrollee
        enrollee_id = claim.get("enrollee_id")
        enrollee = None
        plan = None

        if enrollee_id:
            enrollee = await self._fetch_one(connection, SQL_FETCH_ENROLLEE, {"enrollee_id": enrollee_id})

            if enrollee:
                logger.info(f"Loaded enrollee {enrollee_id}, plan {enrollee.get('plan_id')}")

                # Step 4: Fetch plan
                plan_id = enrollee.get("plan_id")
                if plan_id:
                    plan = await self._fetch_one(connection, SQL_FETCH_PLAN, {"plan_id": plan_id})
                    if plan:
                        logger.info(f"Loaded plan {plan_id}: {plan.get('plan_name')}")

        # Step 5: Fetch tariffs (batch query with agency filter)
        service_codes = list({
            line.get("service_code")
            for line in service_lines
            if line.get("service_code")
        })

        tariffs = {}
        if service_codes and agency_id:
            tariff_rows = await self._fetch_batch(connection, SQL_FETCH_TARIFFS, service_codes, agency_id)
            # Keep only the latest tariff per service_code
            for row in tariff_rows:
                code = row.get("service_code")
                if code and code not in tariffs:
                    tariffs[code] = row

            logger.info(f"Loaded tariffs for {len(tariffs)}/{len(service_codes)} services (agency {agency_id})")
        elif service_codes and not agency_id:
            logger.warning(f"Skipping tariff lookup - no agency_id available for claim {claim_id}")

        # Step 6: Fetch drugs (batch query with agency filter)
        drug_codes = list({
            line.get("drug_code")
            for line in service_lines
            if line.get("drug_code")
        })

        drugs = {}
        if drug_codes and agency_id:
            drug_rows = await self._fetch_batch(connection, SQL_FETCH_DRUGS, drug_codes, agency_id)
            drugs = {row.get("drug_code"): row for row in drug_rows if row.get("drug_code")}

            logger.info(f"Loaded drug catalog for {len(drugs)}/{len(drug_codes)} drugs (agency {agency_id})")
        elif drug_codes and not agency_id:
            logger.warning(f"Skipping drug lookup - no agency_id available for claim {claim_id}")

        # Step 7: Load historical vetting statistics for drugs
        drug_stats = {}
        if drug_codes and agency_id:
            drug_stats = await self.stats_loader.load_drug_stats(connection, agency_id, drug_codes)
            logger.info(f"Loaded historical stats for {len(drug_stats)}/{len(drug_codes)} drugs")

        # Step 8: Load provider risk score (Phase 5)
        provider_risk = None
        provider_id = claim.get("provider_id")
        if provider_id and agency_id:
            provider_risk = await self.stats_loader.load_provider_risk(connection, provider_id, agency_id)
            if provider_risk:
                logger.info(
                    f"Provider {provider_id} risk: {provider_risk['risk_level']} "
                    f"(score {provider_risk['risk_score']:.1f})"
                )

        return {
            "claim": claim,
            "service_lines": service_lines,
            "enrollee": enrollee,
            "plan": plan,
            "tariffs": tariffs,
            "drugs": drugs,
            "drug_stats": drug_stats,  # Historical statistics for intelligent vetting
            "provider_risk": provider_risk,  # Provider risk profile (Phase 5)
        }

    async def list_recent_claims(
        self,
        connection: Any,
        since: Any,
        limit: int,
        agency_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """List claims created at or after `since`, most recent first.

        Discovery index only (claim_id/created_at/status/total_amount) — a caller wanting the
        full vetting picture still calls load_claim_data per claim_id.

        agency_id: pass this for the shared Hayok Medicare database (many agencies coexist,
        filtered by column) — omit it for an org's own dedicated 'vetting' connection (every row
        already belongs to that org; see GET /api/v1/vetting/claims for which case applies).
        """
        if agency_id is not None:
            return await self._fetch_all(
                connection,
                SQL_LIST_RECENT_CLAIMS,
                {"agency_id": agency_id, "since": since, "limit": limit},
            )
        return await self._fetch_all(
            connection,
            SQL_LIST_RECENT_CLAIMS_ALL_AGENCIES,
            {"since": since, "limit": limit},
        )

    async def _fetch_one(
        self,
        connection: Any,
        sql: str,
        params: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Execute query and return first row as dict."""
        try:
            # Handle both asyncpg and aiomysql connections
            if hasattr(connection, "fetchrow"):
                # asyncpg
                row = await connection.fetchrow(sql, **params)
                return dict(row) if row else None
            elif hasattr(connection, "cursor"):
                # aiomysql
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, params)
                    row = await cursor.fetchone()
                    if row:
                        columns = [desc[0] for desc in cursor.description]
                        return dict(zip(columns, row))
                    return None
            else:
                logger.error(f"Unknown connection type: {type(connection)}")
                return None
        except Exception as e:
            logger.error(f"Query failed: {sql[:100]}... Error: {e}")
            raise

    async def _fetch_all(
        self,
        connection: Any,
        sql: str,
        params: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Execute query and return all rows as list of dicts."""
        try:
            if hasattr(connection, "fetch"):
                # asyncpg
                rows = await connection.fetch(sql, **params)
                return [dict(row) for row in rows]
            elif hasattr(connection, "cursor"):
                # aiomysql
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, params)
                    rows = await cursor.fetchall()
                    if rows:
                        columns = [desc[0] for desc in cursor.description]
                        return [dict(zip(columns, row)) for row in rows]
                    return []
            else:
                logger.error(f"Unknown connection type: {type(connection)}")
                return []
        except Exception as e:
            logger.error(f"Query failed: {sql[:100]}... Error: {e}")
            raise

    async def _fetch_batch(
        self,
        connection: Any,
        sql_template: str,
        codes: List[str],
        agency_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Execute batch query with IN clause and optional agency filter.

        Args:
            connection: Database connection
            sql_template: SQL with {placeholders} marker
            codes: List of codes to query
            agency_id: Optional agency ID to filter results

        Returns:
            List of result rows
        """
        if not codes:
            return []

        # Build placeholders
        if hasattr(connection, "fetch"):
            # asyncpg uses $1, $2, etc.
            placeholders = ", ".join([f"${i+1}" for i in range(len(codes))])
            sql = sql_template.replace("{placeholders}", placeholders)

            try:
                rows = await connection.fetch(sql, *codes)
                return [dict(row) for row in rows]
            except Exception as e:
                logger.error(f"Batch query failed: {e}")
                raise
        elif hasattr(connection, "cursor"):
            # aiomysql uses %s for positional, %(name)s for named params
            placeholders = ", ".join(["%s"] * len(codes))
            sql = sql_template.replace("{placeholders}", placeholders)

            try:
                async with connection.cursor() as cursor:
                    # If agency_id is in the SQL template, manually substitute it
                    if "%(agency_id)s" in sql and agency_id is not None:
                        # Replace the named parameter with %s and add to codes list
                        sql = sql.replace("%(agency_id)s", "%s")
                        params = codes + [agency_id]
                        await cursor.execute(sql, params)
                    else:
                        await cursor.execute(sql, codes)

                    rows = await cursor.fetchall()
                    if rows:
                        columns = [desc[0] for desc in cursor.description]
                        return [dict(zip(columns, row)) for row in rows]
                    return []
            except Exception as e:
                logger.error(f"Batch query failed: {e}")
                raise
        else:
            logger.error(f"Unknown connection type: {type(connection)}")
            return []
