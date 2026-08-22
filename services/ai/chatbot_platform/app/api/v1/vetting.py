"""
Vetting API router.

Provides the POST /claim endpoint for AI-assisted claims vetting.
"""

import asyncio
import logging
from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import PlatformError
from app.core.hip_pool_manager import NoVettingConnectionConfigured, get_hip_pool_manager
from app.core.security import require_scoped_org
from app.models.organization import Organization
from app.schemas.vetting import ListClaimsResponse, VetClaimRequest, VetClaimResponse
from app.services.vetting.engine import VettingEngine

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/vetting", tags=["vetting"])

# A "vetting"-scoped key authorizes every route in this router — the HivaTrace fraud/anomaly
# surface. No chatbot_id concept applies here (HivaTrace has no chatbot).
_require_vetting_scope = require_scoped_org("vetting")

MAX_LIST_CLAIMS = 50
"""Same fan-out-bound posture as the orchestrator's MAX_FOR_EACH_ITEMS/MAX_CLAIM_IDS — this route
is the thing those bounds ultimately protect a caller from exceeding, so it enforces its own cap
independent of any caller above it."""


async def _resolve_hip_pool(
    org: Organization,
    connection_id: Optional[UUID],
    db: AsyncSession,
):
    """Resolve which MySQL pool to vet a claim against, for the authenticated `org`.

    Deliberately takes only `org` (never a separately-passed org_id) — connection resolution is
    authorization-sensitive now that a per-org connection genuinely gates access to different
    data, so there must be no way to pass a different org_id than the one the caller actually
    authenticated as.

    Tries the org's own registered 'vetting'-purpose connection first (self-service, per-org —
    see app/core/hip_pool_manager.py and alembic/versions/016_add_connection_purpose.py). Falls
    back to the legacy single hardcoded global pool (app/core/hip_connection.py) only for an org
    still linked via the old Organization.hip_agency_id mechanism and with no such connection
    registered yet — this is what makes rolling out per-org connections a zero-risk deploy for
    the one real partner (Hayok Medicare) using that legacy path today. Raises
    NoVettingConnectionConfigured if neither resolves.
    """
    try:
        return await get_hip_pool_manager().get_pool_for_org(org.id, db, connection_id)
    except NoVettingConnectionConfigured:
        if org.hip_agency_id is None:
            raise
        from app.core.hip_connection import get_hip_pool
        return await get_hip_pool()


@router.post("/claim", response_model=VetClaimResponse)
async def vet_claim(
    request: VetClaimRequest,
    org: Organization = Depends(_require_vetting_scope),
    db: AsyncSession = Depends(get_db),
) -> VetClaimResponse:
    """
    Vet a claim using AI-assisted validation checks.

    This endpoint performs read-only analysis of a claim against:
    - Approved tariffs (price check)
    - Clinical dosage guidelines (dosage check)
    - Enrollee eligibility and coverage (eligibility check)
    - Drug restrictions and flags (drug flag check)

    The service queries the organization's HIP database (read-only)
    and returns structured vetting results plus an optional AI recommendation.

    **Authentication**: Requires X-API-Key header

    **Rate Limit**: Subject to standard API rate limits (60 req/min by default)

    **Response Time**: Typically 200-500ms (deterministic checks only),
    up to 15s with AI recommendation enabled.

    Returns:
        VetClaimResponse with vetting status, check results, and AI recommendation

    Raises:
        400: Invalid request (e.g., malformed claim_id)
        401: Missing or invalid API key
        404: Claim not found in database
        422: Database connection unavailable or query failed
        429: Rate limit exceeded
        500: Internal server error
    """
    try:
        logger.info(
            f"Vetting request: claim={request.claim_id}, org={org.id}, "
            f"checks={request.options.checks or 'all'}"
        )

        pool = await _resolve_hip_pool(org, request.connection_id, db)

        # Acquire connection from pool (will be auto-released via context manager)
        async with pool.acquire() as connection:
            # Add connection type flag for data_loader compatibility
            connection._connection_type = "aiomysql"

            # Run vetting with 60-second timeout to prevent hanging
            engine = VettingEngine()
            result = await asyncio.wait_for(
                engine.vet_claim(
                    claim_id=request.claim_id,
                    org_id=reported_org_id,
                    connection=connection,
                    options=request.options.model_dump(),
                    expected_agency_id=org.hip_agency_id,
                ),
                timeout=60.0
            )

        return VetClaimResponse(**result)

    except asyncio.TimeoutError:
        logger.error(f"Vetting timed out after 60s for claim {request.claim_id}")
        raise HTTPException(
            status_code=504,
            detail="Vetting request timed out after 60 seconds",
        )

    except NoVettingConnectionConfigured:
        raise HTTPException(
            status_code=422,
            detail=(
                "No claims database is configured for your organisation. Register one via "
                "POST /agency/connections with purpose='vetting'."
            ),
        )

    except PlatformError:
        # Re-raise custom exceptions (they have status codes)
        raise

    except HTTPException:
        # Re-raise HTTP exceptions
        raise

    except Exception as e:
        logger.error(f"Vetting failed for claim {request.claim_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Vetting service error: {str(e)}",
        )




@router.get("/claims", response_model=ListClaimsResponse)
async def list_claims(
    since: datetime = Query(..., description="Only claims created at or after this timestamp"),
    limit: int = Query(20, ge=1, le=MAX_LIST_CLAIMS, description=f"Max claims to return (<= {MAX_LIST_CLAIMS})"),
    org: Organization = Depends(_require_vetting_scope),
    db: AsyncSession = Depends(get_db),
) -> ListClaimsResponse:
    """
    List recent claims for the requesting org.

    This is a discovery index (claim_id/created_at/status/total_amount), not a vetting result —
    callers vet individual claims via POST /claim. Resolves the org's own registered 'vetting'
    connection first, falling back to the legacy global pool (app/core/hip_connection.py) only
    if no such connection is registered.

    Filtering by agency_id is keyed on `org.hip_agency_id` alone, never on which mechanism
    resolved the connection: hip_agency_id being set reflects a property of the database itself
    — that it co-mingles multiple agencies' claims and needs row-level scoping — regardless of
    whether that database is reached via the legacy global pool or a newly-registered per-org
    'vetting' connection (e.g. a migrated-in-place shared partner database). An org with no
    hip_agency_id is assumed to have a dedicated, single-tenant database and needs no filter.

    **Authentication**: Requires X-API-Key header

    Raises:
        422: Neither a 'vetting' connection nor a linked HIP agency is configured, or the claim
             database is unreachable
    """
    from app.services.vetting.data_loader import VettingDataLoader

    agency_id = org.hip_agency_id
    try:
        pool = await get_hip_pool_manager().get_pool_for_org(org.id, db)
    except NoVettingConnectionConfigured:
        if org.hip_agency_id is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "No claims database is configured for your organisation. Register one via "
                    "POST /agency/connections with purpose='vetting', or set hip_agency_id via "
                    "PATCH /organizations/{id} to use the shared legacy database."
                ),
            )
        pool = None  # resolved just below, inside the same error handling as the query itself

    try:
        if pool is None:
            from app.core.hip_connection import get_hip_pool
            pool = await get_hip_pool()

        async with pool.acquire() as connection:
            connection._connection_type = "aiomysql"
            loader = VettingDataLoader()
            rows = await asyncio.wait_for(
                loader.list_recent_claims(
                    connection, since=since, limit=limit, agency_id=agency_id
                ),
                timeout=30.0,
            )

        return ListClaimsResponse(claims=rows, count=len(rows))

    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Claim listing timed out after 30 seconds")

    except HTTPException:
        raise

    except Exception as e:
        logger.error(f"Claim listing failed for org {org.id} (agency {agency_id}): {e}", exc_info=True)
        raise HTTPException(status_code=422, detail=f"The claim database could not be queried: {e}")


@router.get("/health")
async def vetting_health() -> dict:
    """
    Health check for vetting service.

    Returns service status and configuration.
    """
    import os
    from app.core.hip_connection import get_hip_pool

    aws_configured = bool(
        os.getenv("AWS_ACCESS_KEY_ID") and
        os.getenv("AWS_SECRET_ACCESS_KEY")
    )

    hip_configured = bool(
        os.getenv("HIP_DB_HOST") and
        os.getenv("HIP_DB_USER")
    )

    # Test HIP connection
    hip_status = "not_configured"
    if hip_configured:
        try:
            pool = await get_hip_pool()
            hip_status = "connected" if pool else "error"
        except Exception as e:
            logger.warning(f"HIP health check failed: {e}")
            hip_status = "error"

    return {
        "service": "vetting",
        "status": "healthy",
        "aws_bedrock_configured": aws_configured,
        "hip_database_status": hip_status,
        "default_checks": os.getenv("VETTING_DEFAULT_CHECKS", "price,dosage,eligibility,drug_flags"),
        "price_tolerance_pct": os.getenv("VETTING_PRICE_TOLERANCE_PCT", "0"),
    }
