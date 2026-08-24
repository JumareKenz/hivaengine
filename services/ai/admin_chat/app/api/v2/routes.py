"""
V2 State-Isolated API Routes.
New endpoints that coexist with v1 routes.
Integrated with metrics, tracing, security audit, and degradation.
"""
import re
import time
import uuid
import logging
from typing import Dict, Any, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.dependencies import authenticate, validate_state_code
from app.core.state_config import state_config_manager
from app.core.state_database import state_database
from app.core.nl_to_sql import state_sql_engine
from app.core.analytics_engine import analytics_engine
from app.core.intelligence import state_intelligence
from app.core.visualization import state_visualization
from app.core.metrics import metrics
from app.core.tracing import query_tracer
from app.core.security_audit import security_audit, RequestContext
from app.core.degradation import degradation_strategy
from app.core.circuit_breaker import CircuitBreakerOpen
from app.models.query_models import StateQueryRequest, StateQueryResponse
from app.services.result_sanitizer import result_sanitizer

# ── Universal engine (replaces v1 OrgSQLGenerationPipeline) ──────────────────
from app.core.universal_nl2sql import get_universal_engine
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.core.connection_manager import get_connection_manager
from app.core.credential_crypto import get_crypto, _zero_bytes
from app.repositories.org_api_key_repo import OrgApiKeyRepository, hash_key, generate_key
from app.repositories.org_connection_repo import OrgConnectionRepository

# ── Platform API models (HivaLink) ────────────────────────────────────────────
from app.models.universal_models import (
    UniversalQueryRequest,
    UniversalQueryResponse,
    PlatformSchemaResponse,
    RegisterOrgRequest,
    RegisterOrgResponse,
    OrgOut,
    PlatformConnectionOut,
    AddConnectionRequest,
    AddConnectionResponse,
)
from app.core.config import settings

logger = logging.getLogger("hiva.v2.routes")

router = APIRouter()


def _build_request_context(http_request: Request, query_id: str) -> RequestContext:
    """Extract request context for audit logging."""
    client_ip = "unknown"
    if http_request.client:
        client_ip = http_request.client.host
    return RequestContext(
        client_ip=client_ip,
        user_agent=http_request.headers.get("user-agent", "unknown"),
        query_id=query_id,
        path=str(http_request.url.path),
        method=http_request.method,
    )


@router.get("/states")
async def list_states(auth: Dict[str, Any] = Depends(authenticate)):
    """List all available states with metadata"""
    return {
        "states": state_config_manager.list_states(),
        "count": len(state_config_manager.list_codes()),
    }


@router.get("/states/{state_code}/context")
async def get_state_context(
    state_code: str,
    auth: Dict[str, Any] = Depends(authenticate),
):
    """Get health context and metadata for a specific state"""
    code = validate_state_code(state_code)
    state = state_config_manager.get_state(code)
    return {
        "code": state.code,
        "name": state.name,
        "region": state.region,
        "capital": state.capital,
        "hospitals": state.hospitals,
        "health_context": state.health_context.strip(),
    }


@router.post("/states/{state_code}/query", response_model=StateQueryResponse)
async def state_query(
    state_code: str,
    request: StateQueryRequest,
    http_request: Request,
    auth: Dict[str, Any] = Depends(authenticate),
):
    """
    Execute a state-isolated natural language query.

    Full pipeline with observability:
    1. Validate state code
    2. Generate SQL with state context (with circuit breaker + degradation)
    3. Validate and rewrite SQL
    4. Enforce state isolation
    5. Execute against database
    6. Sanitize results
    7. Run analytics
    8. Generate narrative
    9. Generate visualization
    """
    start_time = time.time()
    query_id = getattr(http_request.state, "query_id", str(uuid.uuid4()))
    code = state_code.lower().strip()

    # ── Org-code branch: not a Nigerian state (e.g. "claimify") ─────────────────
    if not state_config_manager.validate_state_code(code):
        org_id = auth.get("org_id")
        if not org_id:
            valid_codes = ", ".join(state_config_manager.list_codes())
            raise HTTPException(
                status_code=404,
                detail=f"Unknown state code '{state_code}'. Valid codes: {valid_codes}",
            )
        return await _handle_org_query(
            org_code=code,
            org_name=auth.get("org_name") or code,
            org_id=org_id,
            request=request,
            query_id=query_id,
            start_time=start_time,
        )

    state = state_config_manager.get_state(code)

    # Handle conversational inputs (hello, bye, thanks, help) before SQL pipeline
    from app.core.conversational import detect_conversational, get_conversational_response
    intent = detect_conversational(request.query)
    if intent:
        conv = get_conversational_response(intent, state.name)
        return StateQueryResponse(
            success=True,
            state_code=state.code,
            state_name=state.name,
            query_id=query_id,
            summary=conv["summary"],
            source=conv["source"],
            confidence=conv["confidence"],
            execution_time_ms=round((time.time() - start_time) * 1000, 2),
        )

    degradation_level = 0
    req_ctx = _build_request_context(http_request, query_id)

    # Start trace
    trace = query_tracer.start_trace(
        query_id=query_id,
        state_code=state.code,
        user_id=auth.get("user_id", ""),
    )

    # Track active queries
    metrics.active_queries.labels(state=state.code).inc()

    response = StateQueryResponse(
        success=False,
        state_code=state.code,
        state_name=state.name,
        query_id=query_id,
    )

    try:
        # Step 1: Generate SQL (with degradation fallback)
        sql_result = None
        with query_tracer.span(trace, "sql_generation") as span:
            try:
                sql_result = await state_sql_engine.generate(
                    query=request.query,
                    state=state,
                )
                span.attributes["source"] = sql_result.get("source", "unknown")
                span.attributes["confidence"] = sql_result.get("confidence", 0)

            except CircuitBreakerOpen as e:
                # Groq circuit is open - try cached patterns
                logger.warning(f"Groq circuit open, trying cached pattern: {e}")
                span.attributes["degraded"] = True
                degradation_level = 2

                cached = degradation_strategy.find_cached_pattern(request.query, state)
                if cached:
                    sql_result = {
                        "sql": cached["sql"],
                        "isolation_verified": True,  # cached patterns pre-verified
                        "confidence": 0.7,
                        "source": f"cached_pattern:{cached['pattern_name']}",
                        "error": None,
                        "_cached_narrative": cached["narrative_template"],
                    }
                    span.attributes["cache_hit"] = cached["pattern_name"]
                else:
                    # Level 3: Nothing works
                    degradation_level = 3
                    apology = degradation_strategy.build_apology_response(
                        request.query, state
                    )
                    response.error = apology["error"]
                    response.execution_time_ms = round(
                        (time.time() - start_time) * 1000, 2
                    )
                    return response

        if not sql_result:
            response.error = "SQL generation returned no result"
            return response

        if sql_result.get("error") and not sql_result.get("sql"):
            response.error = sql_result["error"]
            response.source = sql_result.get("source")
            return response

        response.sql = sql_result.get("sql")
        response.isolation_verified = sql_result.get("isolation_verified", False)
        response.confidence = sql_result.get("confidence")
        response.source = sql_result.get("source")

        if not response.isolation_verified:
            # Security event: isolation could not be verified
            security_audit.log_security_event(
                event_type="ISOLATION_VIOLATION_ATTEMPT",
                severity="HIGH",
                user_id=auth.get("user_id"),
                state_code=state.code,
                details={
                    "query": request.query[:200],
                    "sql": (response.sql or "")[:500],
                },
                request_context=req_ctx,
            )
            metrics.record_security_event(
                "ISOLATION_VIOLATION_ATTEMPT", "HIGH", state.code
            )
            metrics.isolation_enforcements.labels(action="blocked").inc()
            response.error = sql_result.get(
                "error", "State isolation could not be verified"
            )
            return response

        metrics.isolation_enforcements.labels(action="verified").inc()

        # Step 2: Execute query
        with query_tracer.span(trace, "database_execution") as span:
            results, final_sql, verified, exec_error = (
                await state_database.execute_query(
                    sql=response.sql,
                    state=state,
                )
            )
            span.attributes["rows_returned"] = len(results) if results else 0
            response.sql = final_sql
            response.isolation_verified = verified

        if exec_error:
            response.error = exec_error
            return response

        # Step 3: Sanitize results
        with query_tracer.span(trace, "result_sanitization") as span:
            sanitized = result_sanitizer.sanitize(results, final_sql)
            response.data = sanitized
            response.row_count = len(sanitized)
            span.attributes["sanitized_rows"] = len(sanitized)

        # Step 4: Analytics (if requested)
        analytics_result = None
        if request.include_analytics and sanitized:
            with query_tracer.span(trace, "analytics") as span:
                try:
                    analytics_result = analytics_engine.analyze(sanitized)
                    response.analytics = analytics_result
                    span.attributes["anomalies"] = len(analytics_result.anomalies)
                    span.attributes["trends"] = len(analytics_result.trends)
                except Exception as e:
                    span.attributes["error"] = str(e)

        # Step 5: Generate narrative
        with query_tracer.span(trace, "narrative_generation") as span:
            try:
                # Use cached narrative template if in degraded mode
                cached_narrative = sql_result.get("_cached_narrative")
                if cached_narrative and degradation_level >= 2:
                    summary = degradation_strategy.format_cached_narrative(
                        cached_narrative, state, sanitized
                    )
                else:
                    summary = await state_intelligence.generate_narrative(
                        query=request.query,
                        results=sanitized,
                        state=state,
                        analytics=analytics_result,
                        sql=final_sql,
                    )
                response.summary = summary
                span.attributes["narrative_length"] = len(summary)
            except Exception:
                response.summary = (
                    f"Query returned {len(sanitized)} results for {state.name}."
                )

        # Step 6: Visualization (if requested)
        if request.include_visualization and sanitized:
            with query_tracer.span(trace, "visualization") as span:
                try:
                    viz = state_visualization.generate(
                        data=sanitized,
                        state=state,
                        query=request.query,
                    )
                    response.visualization = viz
                except Exception as e:
                    span.attributes["error"] = str(e)

        response.success = True

    except Exception as e:
        response.error = f"Query processing failed: {str(e)}"
        logger.error(f"Query {query_id} failed: {e}", exc_info=True)

    finally:
        # Finish trace
        query_tracer.finish_trace(trace)

        # Record metrics
        duration = time.time() - start_time
        response.execution_time_ms = round(duration * 1000, 2)
        status = "success" if response.success else "error"
        metrics.record_query(state.code, status, duration, degradation_level)
        metrics.active_queries.labels(state=state.code).dec()

        # Update circuit breaker gauge
        try:
            from app.services.groq_client import groq_client
            metrics.circuit_breaker_state.labels(
                service="groq_api"
            ).set(groq_client.circuit.state_value)
        except Exception:
            pass

    return response


async def _handle_org_query(
    org_code: str,
    org_name: str,
    org_id: str,
    request: StateQueryRequest,
    query_id: str,
    start_time: float,
) -> StateQueryResponse:
    """
    Route a /states/{code}/query call to the Universal NL2SQL engine when the code
    is not a recognised Nigerian state (e.g. 'claimify').
    Backward-compatible: returns the same StateQueryResponse shape.
    """
    response = StateQueryResponse(
        success=False,
        state_code=org_code,
        state_name=org_name,
        query_id=query_id,
    )

    engine = get_universal_engine()
    if not engine:
        response.error = "Universal NL2SQL engine is not initialised."
        response.execution_time_ms = round((time.time() - start_time) * 1000, 2)
        return response

    try:
        result = await engine.run(
            query=request.query,
            org_id=org_id,
            connection_id=None,  # auto-resolve primary
            user_id=org_id,
            narrate=True,
            org_name=org_name,
        )
    except Exception as exc:
        logger.error("Universal engine failed for org %s: %s", org_id, exc, exc_info=True)
        response.error = f"Query execution failed: {exc}"
        response.execution_time_ms = round((time.time() - start_time) * 1000, 2)
        return response

    response.success = result.success
    response.sql = result.sql_query
    response.data = result.data
    response.row_count = result.row_count
    response.summary = result.answer
    response.confidence = result.confidence
    response.error = result.error
    response.source = result.source
    response.execution_time_ms = round((time.time() - start_time) * 1000, 2)
    return response


@router.get("/endpoints")
async def list_state_endpoints(auth: Dict[str, Any] = Depends(authenticate)):
    """List all state-specific shorthand query endpoints."""
    states = state_config_manager.list_states()
    return {
        "description": "State-specific query endpoints (shorthand for /api/v2/states/{code}/query)",
        "endpoints": [
            {
                "state": s["name"],
                "code": s["code"],
                "query_url": f"/api/v2/{s['code']}/query",
                "context_url": f"/api/v2/{s['code']}/context",
                "canonical_url": f"/api/v2/states/{s['code']}/query",
            }
            for s in states
        ],
    }


# ---------------------------------------------------------------------------
# State-specific shorthand endpoints
# POST /api/v2/{state_code}/query   ←→  POST /api/v2/states/{state_code}/query
# GET  /api/v2/{state_code}/context ←→  GET  /api/v2/states/{state_code}/context
# ---------------------------------------------------------------------------

_STATE_CODES = [
    "zamfara", "kano", "kaduna", "sokoto", "kogi",
    "osun", "adamawa", "rivers", "fct",
]


def _make_state_query_handler(fixed_code: str):
    """Factory: returns a POST /query handler bound to a fixed state code."""
    async def _handler(
        request: StateQueryRequest,
        http_request: Request,
        auth: Dict[str, Any] = Depends(authenticate),
    ) -> StateQueryResponse:
        return await state_query(fixed_code, request, http_request, auth)
    _handler.__name__ = f"query_{fixed_code}"
    return _handler


def _make_state_context_handler(fixed_code: str):
    """Factory: returns a GET /context handler bound to a fixed state code."""
    async def _handler(auth: Dict[str, Any] = Depends(authenticate)):
        return await get_state_context(fixed_code, auth)
    _handler.__name__ = f"context_{fixed_code}"
    return _handler


for _code in _STATE_CODES:
    router.add_api_route(
        f"/{_code}/query",
        _make_state_query_handler(_code),
        methods=["POST"],
        response_model=StateQueryResponse,
        summary=f"Query {_code.upper()} State data",
        tags=["state-endpoints"],
    )
    router.add_api_route(
        f"/{_code}/context",
        _make_state_context_handler(_code),
        methods=["GET"],
        summary=f"Get {_code.upper()} State health context",
        tags=["state-endpoints"],
    )


@router.post("/webhook/telegram")
async def telegram_webhook(http_request: Request):
    """
    Telegram Bot webhook endpoint for inline button callbacks.
    Receives callback_query updates and dispatches to TelegramAlertManager.
    Always returns 200 to prevent Telegram retry storms.
    """
    try:
        from app.core.telegram_alerts import get_telegram_manager
        manager = get_telegram_manager()
        if not manager:
            return {"ok": True, "skipped": True, "reason": "Telegram not initialized"}

        body = await http_request.json()
        callback = body.get("callback_query")
        if not callback:
            return {"ok": True, "skipped": True, "reason": "Not a callback_query"}

        callback_data = callback.get("data", "")
        user_id = callback.get("from", {}).get("id", 0)

        result = await manager.handle_callback(callback_data, user_id)
        return {"ok": True, "result": result}
    except Exception as e:
        logger.error("Telegram webhook error: %s", e)
        return {"ok": True, "error": str(e)}


@router.get("/webhook/telegram/status")
async def telegram_webhook_status():
    """Telegram webhook connection status (no auth required — used by frontend polling)."""
    from app.core.telegram_alerts import get_telegram_manager
    manager = get_telegram_manager()
    if not manager:
        return {"connected": False, "reason": "not initialized"}
    return {
        "connected": True,
        "pending_alerts": manager.pending_alerts_count,
    }


@router.get("/alerts/{alert_id}")
async def get_alert_status(
    alert_id: str,
    auth: Dict[str, Any] = Depends(authenticate),
):
    """Get status of a specific alert (acknowledged, escalated, resolved)."""
    from app.core.telegram_alerts import get_telegram_manager
    manager = get_telegram_manager()
    if not manager:
        raise HTTPException(status_code=503, detail="Telegram alerts not initialized")
    alert = manager.get_alert(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail=f"Alert {alert_id} not found")
    return alert


@router.get("/groq/usage")
async def groq_usage_report(
    auth: Dict[str, Any] = Depends(authenticate),
):
    """Per-state Groq API usage and budget report."""
    from app.core.groq_state_manager import get_state_groq_manager
    manager = get_state_groq_manager()
    if not manager or not manager.is_initialized:
        return {"initialized": False, "message": "StateGroqManager not available"}
    report = await manager.get_usage_report()
    return {"initialized": True, "states": report}


@router.get("/cache/stats")
async def cache_stats(
    auth: Dict[str, Any] = Depends(authenticate),
):
    """Redis cache health and hit/miss statistics."""
    from app.core.redis_cache import get_query_cache
    cache = get_query_cache()
    if not cache or not cache.is_available:
        return {"available": False}
    stats = await cache.get_stats()
    return {"available": True, **stats}


# ═══════════════════════════════════════════════════════════════════════════════
# PLATFORM API — org-scoped, API-key auth
# ═══════════════════════════════════════════════════════════════════════════════

from fastapi import Header
from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformUser:
    """Authenticated platform API caller."""
    org_id: str
    org_role: str  # org_admin | org_viewer
    user_id: str
    key_id: Optional[str] = None
    scope: Optional[list[str]] = None


# ── Auth dependencies ─────────────────────────────────────────────────────────

async def require_platform_api_key(
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
) -> PlatformUser:
    """
    Validate an org API key against the org_api_keys table.
    Returns a PlatformUser on success; raises 401/403 on failure.

    Every route in this v2 platform namespace (query/schema/connections/org-metadata) is the
    HivaLink surface, so a scoped key must list "hivalink" — a key scoped only to "dhis2" (the
    other admin_chat product, reached via /api/v1/portal/*) is rejected here. scope=None (every
    key issued before scoping existed) is unrestricted, unchanged from before.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-API-Key header")

    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")

    pool = get_platform_db()
    repo = OrgApiKeyRepository(pool)
    row = await repo.get_by_hash(hash_key(x_api_key))
    if not row:
        raise HTTPException(status_code=401, detail="Invalid or revoked API key")

    scope = row.get("scope")
    if scope is not None and "hivalink" not in scope:
        raise HTTPException(
            status_code=403,
            detail=f"This API key is not scoped for 'hivalink' (allowed: {scope})",
        )

    # Meters this call — chatbot_platform owns the HIU ledger (services/ai/shared/hiu/__init__.py);
    # reached over the same X-Internal-Secret/PLATFORM_8400_INTERNAL_URL bridge used elsewhere in
    # this service. Fails open if the ledger service itself is unreachable (see HiuClient's
    # docstring); only a genuine 402 (balance actually insufficient) blocks the call here.
    from app.core.config import settings as _hiu_settings
    from shared.hiu import (  # lazy: shared may be unmounted locally
        HiuClient,
        HiuDailyAllowanceExhausted,
        HiuInsufficientBalance,
    )

    hiu_client = HiuClient(
        _hiu_settings.PLATFORM_8400_INTERNAL_URL, _hiu_settings.INTERNAL_BRIDGE_SECRET or ""
    )
    try:
        await hiu_client.debit(row["org_id"], "hivalink", reference=row["id"])
    except HiuDailyAllowanceExhausted as exc:
        raise HTTPException(
            status_code=402,
            detail={"message": str(exc), "code": "daily_allowance_exhausted", "resets_at": exc.resets_at},
        )
    except HiuInsufficientBalance as exc:
        raise HTTPException(
            status_code=402,
            detail={"message": str(exc), "code": "insufficient_balance", "balance": exc.balance},
        )

    # Fire-and-forget last_used_at update
    import asyncio as _asyncio
    _asyncio.create_task(repo.touch_last_used(row["id"]))

    return PlatformUser(
        org_id=row["org_id"],
        org_role=row["org_role"],
        user_id=row.get("created_by") or row["id"],
        key_id=row["id"],
        scope=scope,
    )


async def require_platform_master_key(
    x_master_key: Optional[str] = Header(None, alias="X-Master-Key"),
) -> None:
    """
    Verify the PLATFORM_MASTER_KEY header.
    Used ONLY for org registration — never for query endpoints.
    """
    master = settings.PLATFORM_MASTER_KEY
    if not master:
        raise HTTPException(status_code=503, detail="Platform master key not configured")
    if not x_master_key:
        raise HTTPException(status_code=401, detail="Missing X-Master-Key header")
    if hash_key(x_master_key) != hash_key(master):
        raise HTTPException(status_code=403, detail="Invalid master key")


# ── Query endpoint (HivaLink) ─────────────────────────────────────────────────

@router.post("/platform/query", response_model=UniversalQueryResponse)
async def platform_query(
    request: UniversalQueryRequest,
    user: PlatformUser = Depends(require_platform_api_key),
):
    """
    HivaLink: execute a natural-language query against an org-owned database.

    Auth: X-API-Key header (org-specific API key from org_api_keys table).
    The primary connection is auto-resolved if connection_id is omitted.
    """
    engine = get_universal_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Universal NL2SQL engine not initialised")

    result = await engine.run(
        query=request.query,
        org_id=user.org_id,
        connection_id=request.connection_id,
        user_id=user.user_id,
        session_id=request.session_id,
        max_rows=request.max_rows,
        narrate=request.narrate,
    )

    col_names: Optional[List[str]] = None
    if result.data:
        col_names = list(result.data[0].keys()) if result.data else None

    return UniversalQueryResponse(
        success=result.success,
        query_id=result.query_id,
        sql_query=result.sql_query,
        data=result.data,
        data_column_names=col_names,
        row_count=result.row_count,
        answer=result.answer,
        explanation=result.explanation,
        confidence=result.confidence,
        execution_ms=result.execution_ms,
        error=result.error,
        source=result.source,
        intent=result.intent,
    )


@router.get("/platform/schema", response_model=PlatformSchemaResponse)
async def platform_schema(
    connection_id: Optional[str] = None,
    user: PlatformUser = Depends(require_platform_api_key),
):
    """
    HivaLink: return the structured schema snapshot (tables + columns) for an org-owned
    database — the same cache-first schema UniversalNL2SQLEngine already builds internally
    for every NL query, exposed directly instead of only ever being folded into a query's
    answer text.

    Auth: X-API-Key header. The primary connection is auto-resolved if connection_id is omitted.
    """
    engine = get_universal_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Universal NL2SQL engine not initialised")

    result = await engine.resolve_schema(org_id=user.org_id, connection_id=connection_id)

    return PlatformSchemaResponse(
        success=result.success,
        connection_id=result.connection_id,
        db_type=result.db_type,
        schema_snapshot=result.schema,
        error=result.error,
    )


# ── Org management endpoints ────────────────────────────────────────────────────

@router.post("/platform/orgs", response_model=RegisterOrgResponse)
async def platform_register_org(
    body: RegisterOrgRequest,
    _=Depends(require_platform_master_key),
):
    """
    Register a new organisation on the platform.

    Auth: X-Master-Key header (PLATFORM_MASTER_KEY).
    Returns a one-time org API key that must be stored securely by the caller.
    """
    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")

    pool = get_platform_db()
    org_id = str(uuid.uuid4())
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    # Generate a URL-safe slug from org name
    slug = re.sub(r"[^a-z0-9]+", "-", body.org_name.lower()).strip("-")[:64]

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO orgs (id, slug, name, tier, db_conn_limit)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (slug) DO NOTHING
            """,
            org_id, slug, body.org_name, body.tier, 3,
        )

    # Generate a one-time API key for the new org
    raw_key, key_hash, key_prefix = generate_key()
    key_repo = OrgApiKeyRepository(pool)
    await key_repo.create(
        org_id=org_id,
        name="default",
        key_hash=key_hash,
        key_prefix=key_prefix,
        org_role="org_admin",
    )

    return RegisterOrgResponse(
        org_id=org_id,
        org_name=body.org_name,
        tier=body.tier,
        api_key_raw=raw_key,
        api_key_prefix=key_prefix,
        created_at=now.isoformat(),
    )


@router.get("/platform/orgs/{org_id}", response_model=OrgOut)
async def platform_get_org(
    org_id: str,
    user: PlatformUser = Depends(require_platform_api_key),
):
    """
    Get organisation metadata.

    Auth: X-API-Key header. Callers may only query their own org.
    """
    if user.org_id != org_id:
        raise HTTPException(status_code=403, detail="You may only query your own organisation")

    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")

    pool = get_platform_db()
    async with pool.acquire() as db:
        row = await db.fetchrow("SELECT * FROM orgs WHERE id = $1", org_id)

    if not row:
        raise HTTPException(status_code=404, detail=f"Organisation {org_id} not found")

    return OrgOut(
        org_id=row["id"],
        org_name=row["name"],
        tier=row["tier"],
        db_conn_limit=row.get("db_conn_limit", 3),
        created_at=row["created_at"].isoformat() if row.get("created_at") else None,
    )


# ── Connection endpoints (HivaLink) ───────────────────────────────────────────

@router.get("/platform/connections", response_model=List[PlatformConnectionOut])
async def platform_list_connections(
    user: PlatformUser = Depends(require_platform_api_key),
):
    """
    HivaLink: list database connections for the authenticated org.

    Auth: X-API-Key header.
    """
    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")

    pool = get_platform_db()
    repo = OrgConnectionRepository(pool)
    rows = await repo.list_by_org(user.org_id)

    return [
        PlatformConnectionOut(
            connection_id=r["id"],
            display_name=r["display_name"],
            db_type=r["db_type"],
            status=r["status"],
            is_primary=r["is_primary"],
            last_tested_at=r["last_tested_at"].isoformat() if r.get("last_tested_at") else None,
        )
        for r in rows
    ]


@router.post("/platform/connections", response_model=AddConnectionResponse, status_code=201)
async def platform_add_connection(
    body: AddConnectionRequest,
    user: PlatformUser = Depends(require_platform_api_key),
):
    """
    HivaLink: register a new database connection for the authenticated org.

    Auth: X-API-Key (org_admin role required).
    Credentials are envelope-encrypted at rest. The connection is auto-tested
    after creation; schema discovery runs as a background task.

    If ``extra_options.dhis2_api_url`` is set, a DHIS2 metadata seeder will
    enrich Schema Sage with UID→displayName mappings after schema discovery.
    """
    if user.org_role != "org_admin":
        raise HTTPException(status_code=403, detail="org_admin role required")

    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")

    pool = get_platform_db()
    repo = OrgConnectionRepository(pool)
    crypto = get_crypto()
    manager = get_connection_manager()

    # Enforce per-org connection limit
    existing = await repo.list_by_org(user.org_id)
    active_count = sum(1 for r in existing if r.get("status") in ("active", "testing"))
    if active_count >= settings.MAX_POOLS_PER_ORG:
        raise HTTPException(
            status_code=409,
            detail=f"Connection limit ({settings.MAX_POOLS_PER_ORG}) reached. Delete an existing connection first.",
        )

    # Encrypt credentials
    dek = crypto.generate_dek()
    try:
        encrypted = crypto.encrypt_connection(
            {
                "host": body.host,
                "database_name": body.database_name,
                "username": body.username,
                "password": body.password,
            },
            dek,
        )
        key_id = crypto.wrap_dek(dek, user.org_id)
    finally:
        _zero_bytes(dek)

    row = await repo.create(
        org_id=user.org_id,
        display_name=body.display_name,
        db_type=body.db_type,
        host_encrypted=encrypted["host"],
        port=body.port,
        database_name_encrypted=encrypted["database_name"],
        username_encrypted=encrypted["username"],
        encrypted_password=encrypted["password"],
        encryption_key_id=key_id,
        ssl_mode=body.ssl_mode,
        ssl_ca_cert_encrypted=None,
        extra_options=body.extra_options,
        is_primary=body.is_primary,
        created_by=user.user_id,
    )
    conn_id = row["id"]

    # Auto-test using plaintext credentials (no decryption needed)
    test_result = await manager.test_connection(
        host=body.host,
        port=body.port,
        db_type=body.db_type,
        database_name=body.database_name,
        username=body.username,
        password=body.password,
        ssl_mode=body.ssl_mode,
    )
    test_passed = test_result.get("success", False)
    await repo.update_test_result(
        conn_id, user.org_id,
        success=test_passed,
        error=test_result.get("message") if not test_passed else None,
    )

    # Background: schema discovery + Schema Sage onboarding
    import asyncio as _asyncio

    async def _bg_onboard():
        try:
            from app.services.schema_discovery import discover_schema
            from app.services.schema_sage.onboard_handler import handle_onboard_event
            from app.services.schema_sage.models import OnboardPayload, RawSchema, RawTable, RawColumn

            # Build pool from plaintext so discovery doesn't need DB decryption
            await manager.build_pool_from_plaintext(
                conn_id=conn_id,
                db_type=body.db_type,
                host=body.host,
                port=body.port,
                database_name=body.database_name,
                username=body.username,
                password=body.password,
                org_id=user.org_id,
            )

            # Get the stored row for discovery (has id, db_type, etc.)
            stored_row = await repo.get_by_id(conn_id, user.org_id)
            if not stored_row:
                return

            schema = await discover_schema(stored_row, user.org_id, manager)

            raw_tables = [
                RawTable(
                    name=t["name"],
                    estimated_rows=t.get("estimated_rows", 0),
                    columns=[
                        RawColumn(
                            name=c["name"],
                            type=c.get("type", "text"),
                            nullable=c.get("nullable", True),
                            is_primary_key=(c.get("key", "") == "PRI"),
                            key=c.get("key", ""),
                        )
                        for c in t.get("columns", [])
                    ],
                )
                for t in schema.get("tables", [])
            ]
            payload = OnboardPayload(
                connection_id=conn_id,
                org_id=user.org_id,
                org_name=user.org_id,
                db_type=body.db_type,
                schema=RawSchema(tables=raw_tables),
            )
            await handle_onboard_event(payload, pool)

            # DHIS2 metadata enrichment if requested
            dhis2_url = (body.extra_options or {}).get("dhis2_api_url")
            if dhis2_url:
                from app.services.dhis2_metadata import seed_dhis2_metadata
                await seed_dhis2_metadata(
                    connection_id=conn_id,
                    org_id=user.org_id,
                    dhis2_api_url=dhis2_url,
                    username=body.username,
                    password=body.password,
                    platform_pool=pool,
                )
        except Exception as exc:
            logger.warning("Background onboarding failed for conn %s: %s", conn_id, exc)

    _asyncio.create_task(_bg_onboard())

    return AddConnectionResponse(
        connection_id=conn_id,
        display_name=body.display_name,
        db_type=body.db_type,
        status="active" if test_passed else "error",
        test_passed=test_passed,
        server_version=test_result.get("server_version"),
        tables_count=test_result.get("tables_count"),
        message=test_result.get("message"),
    )
