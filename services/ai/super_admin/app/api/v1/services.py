"""Service health monitoring and systemd control."""

import asyncio
import logging
import subprocess

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import require_super_admin
from app.core.audit_middleware import write_audit_log
from app.core.config import settings
from app.core.database import get_db
from app.models.super_admin import SuperAdmin
from app.schemas.services import (
    NginxLogsResponse,
    RestartRequest,
    RestartResponse,
    ServiceStatus,
    ServicesOverview,
)
from app.services.systemd_service import KNOWN_SERVICES, get_systemd_status, restart_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/services", tags=["services"])

SERVICE_URLS = {
    "hiva-main-rag": settings.MAIN_RAG_URL,
    "hiva-admin-chat": settings.ADMIN_CHAT_URL,
    "hiva-chatbot-platform": settings.CHATBOT_PLATFORM_URL,
    "hiva-voice": settings.VOICE_SERVICE_URL,
    "hiva-celery-worker": None,
    "hiva-celery-beat": None,
    "hiva-orchestrator": settings.ORCHESTRATOR_URL,
    "hiva-super-admin": f"http://localhost:{settings.PORT}",
}

# hiva-compiler runs in Docker, not systemd — no systemd unit to query, so it gets its own
# HTTP-only status path (_build_docker_service_status) instead of going through KNOWN_SERVICES.
DOCKER_SERVICES = {
    "hiva-compiler": {
        "display_name": "HIVA Compiler",
        "port": 8700,
        "health_path": "/api/health",
        "url": settings.HIVA_COMPILER_URL,
    },
}


async def _http_health(url: str | None, path: str | None) -> tuple[bool, int | None]:
    if not url or not path:
        return False, None
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{url}{path}")
            return resp.status_code < 500, resp.status_code
    except Exception:
        return False, None


async def _build_docker_service_status(name: str, meta: dict) -> ServiceStatus:
    """No systemd unit to query for a Docker-run service — reports HTTP health only,
    systemd fields left as 'n/a' so the frontend can render this distinctly from a systemd
    unit that's actually down."""
    healthy, code = await _http_health(meta["url"], meta.get("health_path"))
    return ServiceStatus(
        name=name,
        display_name=meta["display_name"],
        port=meta.get("port") or 0,
        systemd_unit="n/a (docker)",
        systemd_state="n/a",
        systemd_sub_state="n/a",
        http_healthy=healthy,
        http_status_code=code,
        memory_mb=None,
        cpu_percent=None,
        uptime_seconds=None,
    )


async def _build_service_status(unit: str, meta: dict) -> ServiceStatus:
    sd = get_systemd_status(unit)
    url = SERVICE_URLS.get(unit)
    health_path = meta.get("health_path")
    if health_path is None:
        # No HTTP surface to probe (e.g. celery workers) — systemd's own active/running state
        # is the only signal available, so that's what "healthy" means here. Falling through to
        # _http_health would always report unhealthy (no url/path to hit), permanently showing
        # a false "Down" on every otherwise-fine background worker.
        healthy, code = sd["active_state"] == "active", None
    else:
        healthy, code = await _http_health(url, health_path)
    return ServiceStatus(
        name=unit,
        display_name=meta["display_name"],
        port=meta.get("port") or 0,
        systemd_unit=unit,
        systemd_state=sd["active_state"],
        systemd_sub_state=sd["sub_state"],
        http_healthy=healthy,
        http_status_code=code,
        memory_mb=sd.get("memory_mb"),
        cpu_percent=None,
        uptime_seconds=sd.get("uptime_seconds"),
    )


@router.get("", response_model=ServicesOverview)
async def list_services(admin: SuperAdmin = Depends(require_super_admin)):
    tasks = [_build_service_status(unit, meta) for unit, meta in KNOWN_SERVICES.items()]
    tasks += [_build_docker_service_status(name, meta) for name, meta in DOCKER_SERVICES.items()]
    statuses = await asyncio.gather(*tasks)
    # http_healthy already IS the right single signal per service — a real HTTP check where one
    # exists, systemd's own active/running state for services with no HTTP surface (celery),
    # and the Docker health check for hiva-compiler (see _build_service_status /
    # _build_docker_service_status). Additionally requiring systemd_state == "active" here on
    # top of that double-counted the same signal and could disagree with it: hiva-main-rag's
    # systemd unit can show "inactive" while a different unit that also binds port 8000 is
    # actually the one answering — http_healthy correctly reflects that port 8000 is fine, but
    # this second check didn't, once making all_healthy=true even with a genuinely down service
    # elsewhere purely by coincidence of the numbers matching.
    healthy_count = sum(1 for s in statuses if s.http_healthy)
    all_healthy = healthy_count == len(statuses)
    return ServicesOverview(
        services=list(statuses),
        all_healthy=all_healthy,
        healthy_count=healthy_count,
        total_count=len(statuses),
    )


@router.get("/{service_name}", response_model=ServiceStatus)
async def get_service(
    service_name: str,
    admin: SuperAdmin = Depends(require_super_admin),
):
    if service_name not in KNOWN_SERVICES:
        raise HTTPException(status_code=404, detail=f"Unknown service: {service_name}. "
                            f"Known: {list(KNOWN_SERVICES.keys())}")
    meta = KNOWN_SERVICES[service_name]
    return await _build_service_status(service_name, meta)


@router.post("/{service_name}/restart", response_model=RestartResponse)
async def restart_svc(
    service_name: str,
    body: RestartRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db=Depends(get_db),
):
    if service_name not in KNOWN_SERVICES:
        raise HTTPException(status_code=404, detail=f"Unknown service: {service_name}")
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail='Set "confirm": true in the request body to execute the restart.'
        )

    success, message = restart_service(service_name)
    await write_audit_log(
        db, "RESTART_SERVICE", "service", "POST",
        f"/api/v1/admin/services/{service_name}/restart",
        resource_id=service_name,
        new_value={"reason": body.reason, "success": success},
        success=success,
        error_message=None if success else message,
    )
    logger.info("Service restart %s by %s: %s", service_name, admin.email, message)
    return RestartResponse(service=service_name, restarted=success, message=message)


@router.get("/nginx/logs", response_model=NginxLogsResponse)
async def get_nginx_logs(
    lines: int = Query(100, ge=1, le=1000),
    admin: SuperAdmin = Depends(require_super_admin),
):
    log_path = settings.NGINX_ACCESS_LOG
    try:
        result = subprocess.run(
            ["tail", f"-n{lines}", log_path],
            capture_output=True, text=True, timeout=5,
        )
        log_lines = result.stdout.strip().splitlines()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not read log: {e}")
    return NginxLogsResponse(lines=log_lines, log_path=log_path, line_count=len(log_lines))
