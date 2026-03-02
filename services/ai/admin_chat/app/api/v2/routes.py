"""
V2 State-Isolated API Routes.
New endpoints that coexist with v1 routes.
Integrated with metrics, tracing, security audit, and degradation.
"""
import time
import uuid
import logging
from typing import Dict, Any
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
    code = validate_state_code(state_code)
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
