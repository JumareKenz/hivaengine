"""Public, unauthenticated gateway mounted at /api/public/ask/*.

Three endpoints:
  GET  /tenants   — list of selectable tenants (org slug + display name + state)
  POST /query     — general-mode OR scoped-mode Q&A; rate-limited per IP
  GET  /health    — gateway health (Redis + LLM chain reachability)

This router is deliberately mounted OUTSIDE /api/v1 to keep public traffic on
its own path prefix — easier to rate-limit / alert / gate at the nginx layer,
and cleaner isolation from the authenticated API surface.
"""

import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.organization import Organization
from app.schemas.public_ask import (
    PublicHealth,
    PublicQueryRequest,
    PublicQueryResponse,
    PublicTenant,
)
from app.services.public_ask_service import (
    TenantNotPublicError,
    handle_query,
)
from app.services.public_rate_limiter import (
    check_and_increment,
    get_public_redis,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/public/ask", tags=["public-ask"])


def _client_ip(request: Request) -> str:
    """Honour X-Forwarded-For when nginx is in front; fall back to direct peer."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "0.0.0.0"


def _require_enabled() -> None:
    if not settings.PUBLIC_ASK_ENABLED:
        raise HTTPException(
            status_code=503,
            detail="Public ask gateway is disabled.",
        )


@router.get("/tenants", response_model=List[PublicTenant])
async def list_public_tenants(
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> List[PublicTenant]:
    _require_enabled()
    result = await db.execute(
        select(
            Organization.slug,
            Organization.name,
            Organization.state_code,
        )
        .where(
            Organization.is_active.is_(True),
            Organization.is_public_facing.is_(True),
        )
        .order_by(Organization.name.asc())
    )
    tenants = [
        PublicTenant(code=row.slug, display_name=row.name, state=row.state_code)
        for row in result.fetchall()
    ]
    # Tenant list changes rarely; cache at any CDN/browser for 5 minutes.
    response.headers["Cache-Control"] = "public, max-age=300"
    return tenants


@router.post("/query", response_model=PublicQueryResponse)
async def public_query(
    req: PublicQueryRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> PublicQueryResponse:
    _require_enabled()

    ip = _client_ip(request)
    user_agent = request.headers.get("user-agent", "")

    # ── 1. Rate-limit (fails open on Redis outage) ──────────────────────────
    decision = await check_and_increment(ip)
    if not decision.allowed:
        logger.info(
            "public_ask rate_limited ip=%s reason=%s min=%d day=%d",
            ip, decision.reason, decision.minute_count, decision.day_count,
        )
        retry_after = 60 if decision.reason == "per_minute" else 3600
        raise HTTPException(
            status_code=429,
            detail=(
                "Too many requests. Please slow down and try again in a moment."
                if decision.reason == "per_minute"
                else "Daily request limit reached. Please try again tomorrow."
            ),
            headers={"Retry-After": str(retry_after)},
        )

    # ── 2. Delegate to the orchestrator ─────────────────────────────────────
    try:
        result = await handle_query(
            db=db,
            query=req.query.strip(),
            tenant_code=(req.tenant_code.strip() if req.tenant_code else None) or None,
            session_id=req.session_id,
            ip=ip,
            user_agent=user_agent,
        )
    except TenantNotPublicError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"Tenant '{exc.code}' is not available on the public gateway.",
        )

    return PublicQueryResponse(
        answer=result.answer,
        mode=result.mode,  # type: ignore[arg-type]
        tenant_code=result.tenant_code,
        sources=result.sources,
        session_id=result.session_id,
        latency_ms=result.latency_ms,
    )


@router.get("/health", response_model=PublicHealth)
async def public_health() -> PublicHealth:
    if not settings.PUBLIC_ASK_ENABLED:
        return PublicHealth(status="disabled", redis="unavailable")

    redis_ok = False
    r = get_public_redis()
    if r is not None:
        try:
            pong = await r.ping()
            redis_ok = bool(pong)
        except Exception:
            redis_ok = False

    return PublicHealth(
        status="ok" if redis_ok else "degraded",
        redis="ok" if redis_ok else "unavailable",
    )
