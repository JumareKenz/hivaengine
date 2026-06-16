"""
Enhanced Health Checks - Kubernetes-compatible liveness, readiness, and startup probes.
"""
from typing import Dict, Any
from fastapi import APIRouter
from app.core.config import settings

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness_probe():
    """
    Liveness probe - Is the process running?
    Kubelet restarts pod if this fails.
    """
    return {"status": "alive"}


@router.get("/health/ready")
async def readiness_probe():
    """
    Readiness probe - Is the service ready to accept traffic?
    Kubelet removes from load balancer if this fails.
    """
    checks = {}

    # Check database
    try:
        from app.services.database_service import database_service
        checks["database"] = database_service.pool is not None
    except Exception:
        checks["database"] = False

    # Check state config
    try:
        from app.core.state_config import state_config_manager
        checks["state_config"] = (
            state_config_manager._initialized
            and len(state_config_manager.list_codes()) == 9
        )
    except Exception:
        checks["state_config"] = False

    # Check LLM API key (Groq primary, legacy alias deprecated fallback)
    checks["llm_configured"] = bool(settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY)

    # Check circuit breakers
    try:
        from app.services.groq_client import groq_client
        cb = getattr(groq_client, "circuit", None)
        if cb:
            from app.core.circuit_breaker import CircuitState
            checks["groq_circuit"] = cb.state != CircuitState.OPEN
        else:
            checks["groq_circuit"] = True
    except Exception:
        checks["groq_circuit"] = True

    all_ready = all(checks.values())
    status_code = 200 if all_ready else 503

    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if all_ready else "not_ready",
            "checks": checks,
        },
    )


@router.get("/health/startup")
async def startup_probe():
    """
    Startup probe - Has the service completed initialization?
    Prevents premature traffic during slow startup.
    """
    checks = {}

    try:
        from app.services.database_service import database_service
        checks["database_initialized"] = database_service._initialized
    except Exception:
        checks["database_initialized"] = False

    try:
        from app.core.state_config import state_config_manager
        checks["states_loaded"] = state_config_manager._initialized
        if state_config_manager._initialized:
            checks["state_count"] = len(state_config_manager.list_codes())
    except Exception:
        checks["states_loaded"] = False

    all_started = all(
        v for k, v in checks.items() if isinstance(v, bool)
    )

    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=200 if all_started else 503,
        content={
            "status": "started" if all_started else "starting",
            "checks": checks,
        },
    )


@router.get("/metrics")
async def prometheus_metrics():
    """Prometheus-compatible metrics endpoint (v2 state + agency org metrics)."""
    from app.core.metrics import metrics as state_metrics
    from app.core.prometheus_metrics import agency_metrics
    from fastapi.responses import PlainTextResponse

    sections = [state_metrics.to_prometheus(), agency_metrics.to_prometheus()]
    combined = "\n\n".join(s for s in sections if s.strip())
    return PlainTextResponse(
        content=combined,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
