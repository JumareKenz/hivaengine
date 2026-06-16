"""
Data loader for claims vetting.

All database queries for the vetting service live here.
Fetches claim, enrollee, tariff, and drug data in minimal round-trips.
"""

import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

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
"""


class VettingDataLoader:
    """
    Loads all data required for vetting a claim.

    Uses the existing DynamicConnectionManager to query org databases.
    All queries are async and read-only.
    """

    async def load_claim_data(
        self,
        claim_id: str,
        connection: Any,  # Database connection from ConnectionManager
    ) -> Dict[str, Any]:
        """
        Fetch all data needed to vet a claim.

        Args:
            claim_id: Claim identifier
            connection: Database connection (from DynamicConnectionManager)

        Returns:
            Dictionary containing:
                - claim: Claim header
                - service_lines: List of line items
                - enrollee: Enrollee record
                - plan: Benefit plan (if found)
                - tariffs: Map of service_code -> tariff data
                - drugs: Map of drug_code -> drug data

        Raises:
            ClaimNotFoundError: If claim does not exist
        """
        # Step 1: Fetch claim header
        claim = await self._fetch_one(connection, SQL_FETCH_CLAIM_HEADER, {"claim_id": claim_id})

        if not claim:
            from app.core.exceptions import PlatformError
            raise PlatformError(f"Claim {claim_id} not found", status_code=404)

        logger.info(f"Loaded claim {claim_id}, enrollee {claim.get('enrollee_id')}")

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

        # Step 5: Fetch tariffs (batch query)
        service_codes = list({
            line.get("service_code")
            for line in service_lines
            if line.get("service_code")
        })

        tariffs = {}
        if service_codes:
            tariff_rows = await self._fetch_batch(connection, SQL_FETCH_TARIFFS, service_codes)
            # Keep only the latest tariff per service_code
            for row in tariff_rows:
                code = row.get("service_code")
                if code and code not in tariffs:
                    tariffs[code] = row

            logger.info(f"Loaded tariffs for {len(tariffs)}/{len(service_codes)} services")

        # Step 6: Fetch drugs (batch query)
        drug_codes = list({
            line.get("drug_code")
            for line in service_lines
            if line.get("drug_code")
        })

        drugs = {}
        if drug_codes:
            drug_rows = await self._fetch_batch(connection, SQL_FETCH_DRUGS, drug_codes)
            drugs = {row.get("drug_code"): row for row in drug_rows if row.get("drug_code")}

            logger.info(f"Loaded drug catalog for {len(drugs)}/{len(drug_codes)} drugs")

        return {
            "claim": claim,
            "service_lines": service_lines,
            "enrollee": enrollee,
            "plan": plan,
            "tariffs": tariffs,
            "drugs": drugs,
        }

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
    ) -> List[Dict[str, Any]]:
        """
        Execute batch query with IN clause.

        Args:
            connection: Database connection
            sql_template: SQL with {placeholders} marker
            codes: List of codes to query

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
            # aiomysql uses %s
            placeholders = ", ".join(["%s"] * len(codes))
            sql = sql_template.replace("{placeholders}", placeholders)

            try:
                async with connection.cursor() as cursor:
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
