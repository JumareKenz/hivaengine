"""
Admin Chat Service - Main FastAPI Application
Natural language to SQL analytics for internal staff
"""
import asyncio
import logging
import sys
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from contextlib import asynccontextmanager
import httpx
import uvicorn

from app.core.config import settings
from app.services.database_service import database_service
from app.services.schema_mapper import schema_mapper
from app.services.domain_router import domain_router

# Phase 0: org DB connection infrastructure
from app.core.platform_db import (
    init_platform_db,
    close_platform_db,
    is_platform_db_available,
    get_platform_db,
)
from app.core.credential_crypto import init_crypto
from app.core.connection_manager import init_connection_manager, get_connection_manager

# Shared feature flags — importable by all five services
sys.path.insert(0, "/opt/hiva/services/ai")
from shared.feature_flags import flags as feature_flags

logger = logging.getLogger("hiva.main")

# Import Vanna service (optional)
try:
    from app.services.vanna_service import vanna_service
    VANNA_AVAILABLE = True
except ImportError:
    VANNA_AVAILABLE = False
    vanna_service = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown"""
    # Startup
    print("Starting Admin Chat Service...")
    print(f"   Service: {settings.SERVICE_NAME}")
    print(f"   Host: {settings.HOST}")
    print(f"   Port: {settings.PORT}")

    # --- Vault initialization (must be first: other features read secrets from it) ---
    if settings.VAULT_ENABLED:
        print("Initializing HashiCorp Vault...")
        try:
            from app.core.vault_client import initialize_vault
            vault = initialize_vault(
                vault_url=settings.VAULT_URL,
                role_id=settings.VAULT_ROLE_ID,
                secret_id=settings.VAULT_SECRET_ID,
                mount_point=settings.VAULT_MOUNT_POINT,
            )
            health = vault.health_check()
            print(f"   Vault connected: sealed={health.get('sealed', 'unknown')}")
        except Exception as e:
            print(f"   Vault initialization failed: {e} — using env fallbacks")

    # --- Database ---
    print("Initializing database connection...")
    await database_service.initialize()

    if database_service.pool:
        print("   Database connection pool initialized")

        # Schema mapper
        print("   Initializing schema mapper...")
        try:
            await schema_mapper.initialize()
            print("   Schema mapper initialized")
        except Exception as e:
            print(f"   Schema mapper initialization error: {e}")

        # Domain router
        print("   Initializing domain router...")
        try:
            await domain_router.initialize()
            print("   Domain router initialized")
        except Exception as e:
            print(f"   Domain router initialization error: {e}")

        # Vanna AI
        if settings.USE_VANNA_AI and VANNA_AVAILABLE:
            print("   Initializing Vanna AI...")
            try:
                vanna_initialized = await vanna_service.initialize()
                if vanna_initialized:
                    print("   Vanna AI initialized successfully")
                else:
                    print("   Vanna AI initialization failed, will use legacy SQL generator")
            except Exception as e:
                print(f"   Vanna AI initialization error: {e}, will use legacy SQL generator")
        elif settings.USE_VANNA_AI:
            print("   Vanna AI not available (package not installed), will use legacy SQL generator")
    else:
        print("   Database not configured - admin insights will be disabled")

    # --- Phase 0: Credential crypto + platform DB + connection manager ---
    print("Initializing org DB infrastructure...")
    try:
        # Initialise CredentialCrypto (Vault transit or HKDF local key)
        vault_for_crypto = None
        if settings.VAULT_ENABLED:
            try:
                from app.core.vault_client import get_vault_client
                vault_for_crypto = get_vault_client()
            except Exception:
                pass

        init_crypto(
            master_key_b64=settings.MASTER_ENCRYPTION_KEY,
            vault_client=vault_for_crypto,
            vault_transit_mount=settings.VAULT_TRANSIT_MOUNT,
        )
        print("   CredentialCrypto initialized")
    except Exception as e:
        print(f"   CredentialCrypto init failed: {e} — agency endpoints will be unavailable")

    if settings.PLATFORM_DB_URL:
        try:
            await init_platform_db(
                dsn=settings.PLATFORM_DB_URL,
                auto_migrate=settings.PLATFORM_DB_AUTO_MIGRATE,
            )
            print("   Platform metadata DB connected")
        except Exception as e:
            print(f"   Platform DB init failed: {e} — agency endpoints will return 503")
    else:
        print("   PLATFORM_DB_URL not set — agency endpoints will return 503")

    try:
        from app.core.credential_crypto import get_crypto
        crypto = get_crypto()
        mgr = init_connection_manager(
            crypto=crypto,
            max_pools_per_org=settings.MAX_POOLS_PER_ORG,
            idle_timeout=settings.POOL_IDLE_TIMEOUT_SECONDS,
        )
        print(f"   DynamicConnectionManager ready (max_pools_per_org={settings.MAX_POOLS_PER_ORG})")

        # Schedule idle pool eviction every 60 seconds
        try:
            from apscheduler.schedulers.asyncio import AsyncIOScheduler
            pool_scheduler = AsyncIOScheduler(timezone="UTC")
            pool_scheduler.add_job(
                mgr.evict_idle_pools,
                trigger="interval",
                seconds=60,
                id="evict_idle_pools",
                name="Evict idle org DB pools",
            )
            pool_scheduler.start()
            print("   Idle pool eviction task scheduled (60s interval)")

            # Schedule connection health monitor (every 4-6 hours)
            try:
                from app.services.connection_health_monitor import monitor_all_connections
                from app.core.config import settings as _settings
                interval = getattr(_settings, "CONNECTION_HEALTH_CHECK_INTERVAL", 14400)
                if interval > 0:
                    pool_scheduler.add_job(
                        monitor_all_connections,
                        trigger="interval",
                        seconds=interval,
                        id="connection_health_monitor",
                        name="Monitor org DB connection health",
                        replace_existing=True,
                    )
                    print(f"   Connection health monitor scheduled ({interval}s interval)")
            except Exception as e:
                print(f"   Health monitor scheduler failed to start: {e}")
        except Exception as e:
            print(f"   Pool eviction scheduler failed to start: {e}")
    except Exception as e:
        print(f"   ConnectionManager init skipped: {e}")

    # --- Universal NL2SQL engine (v2+ platform) ───────────────────────────────
    print("Initializing Universal NL2SQL engine...")
    try:
        from app.core.universal_nl2sql import init_universal_engine
        init_universal_engine(
            platform_pool=get_platform_db() if is_platform_db_available() else None,
            connection_manager=get_connection_manager(),
            crypto=get_crypto(),
        )
        print("   Universal NL2SQLEngine ready")
    except Exception as e:
        print(f"   Universal engine init failed: {e} — platform endpoints will return 503")

    # --- State configuration (v2) ---
    if settings.ENABLE_STATE_ISOLATION:
        print("Initializing state configuration for v2...")
        try:
            from app.core.state_config import state_config_manager
            state_config_manager.initialize(settings.STATE_CONFIG_PATH)
            states = state_config_manager.list_codes()
            print(f"   State config loaded: {len(states)} states ({', '.join(states)})")
        except Exception as e:
            print(f"   State configuration error: {e} - v2 endpoints may not work")

    # --- Redis cache ---
    redis_url = None
    try:
        from app.core.vault_client import get_vault_client
        vault = get_vault_client()
        if vault:
            redis_url = vault.get_redis_url()
    except Exception:
        pass
    if not redis_url:
        redis_url = settings.REDIS_URL

    if redis_url:
        print("Initializing Redis cache...")
        try:
            from app.core.redis_cache import initialize_cache
            cache = await initialize_cache(redis_url, settings.REDIS_MAX_CONNECTIONS)
            if cache.is_available:
                print(f"   Redis cache connected: {redis_url}")
            else:
                print("   Redis cache failed to connect — caching disabled")
        except Exception as e:
            print(f"   Redis initialization failed: {e} — caching disabled")
    else:
        print("   Redis not configured — caching disabled")

    # --- Feature flags ---
    print(
        "Feature flags: "
        f"VOICE={str(feature_flags.voice_enabled).lower()} "
        f"TRIAGE={str(feature_flags.triage_agent_enabled).lower()} "
        f"MULTILINGUAL={str(feature_flags.multilingual_enabled).lower()} "
        f"REPORTING={str(feature_flags.reporting_enabled).lower()} "
        f"WHATSAPP={str(feature_flags.whatsapp_enabled).lower()} "
        f"VOICE_TEST_UI={str(feature_flags.voice_test_ui_enabled).lower()}"
    )

    # --- Per-state Groq manager ---
    if settings.ENABLE_STATE_ISOLATION:
        print("Initializing per-state Groq manager...")
        try:
            from app.core.groq_state_manager import initialize_state_groq
            import yaml
            from pathlib import Path
            groq_config_path = Path(__file__).parent / "config" / "groq.yaml"
            state_configs = None
            if groq_config_path.exists():
                with open(groq_config_path) as f:
                    raw = yaml.safe_load(f)
                state_configs = raw.get("groq", {}).get("states")
            manager = initialize_state_groq(state_configs)
            print(f"   StateGroqManager: {manager.state_count} state clients")
        except Exception as e:
            print(f"   StateGroqManager initialization failed: {e} — using shared Groq client")

    # --- Telegram alerts ---
    telegram_token = None
    try:
        from app.core.vault_client import get_vault_client
        vault = get_vault_client()
        if vault:
            telegram_token = vault.get_telegram_token()
    except Exception:
        pass
    if not telegram_token:
        telegram_token = settings.TELEGRAM_BOT_TOKEN

    if telegram_token and settings.TELEGRAM_ENABLED:
        print("Initializing Telegram alert system...")
        try:
            from app.core.telegram_alerts import initialize_telegram
            tg = initialize_telegram(telegram_token)
            print(f"   Telegram alerts enabled (pending alerts: {tg.pending_alerts_count})")
        except Exception as e:
            print(f"   Telegram initialization failed: {e}")
    else:
        print("   Telegram alerts disabled (TELEGRAM_ENABLED=False or no token)")

    # --- Morning briefing scheduler + clinical reports ---
    if settings.BRIEFING_ENABLED:
        print("Initializing morning briefing scheduler...")
        try:
            from app.core.briefing import initialize_briefing
            scheduler = initialize_briefing()
            print(f"   Briefing scheduler running: {scheduler.is_running}")
        except Exception as e:
            print(f"   Briefing scheduler failed: {e}")

        # Ensure idempotency table for clinical reports exists in platform PostgreSQL
        try:
            from app.services.clinical_reporting import ensure_log_table
            await ensure_log_table()
            print("   Clinical report log table ensured")
        except Exception as e:
            print(f"   Clinical report log table setup failed (non-fatal): {e}")
    else:
        print("   Morning briefings disabled (BRIEFING_ENABLED=False)")

    # --- Schema Sage periodic drift check (24h asyncio loop) -------------------
    if settings.PLATFORM_DB_URL:
        try:
            from app.core.platform_db import get_platform_db as _get_pdb
            from app.core.config import settings as _settings
            sage_drift_interval = getattr(_settings, "SAGE_DRIFT_CHECK_INTERVAL", 86400)

            async def _sage_drift_loop():
                import asyncio as _aio
                while True:
                    await _aio.sleep(sage_drift_interval)
                    try:
                        from app.services.schema_sage_tasks import run_drift_checks
                        await run_drift_checks(_get_pdb())
                    except Exception as _e:
                        print(f"   Schema Sage drift check error (non-fatal): {_e}")

            asyncio.create_task(_sage_drift_loop())
            print(f"   Schema Sage drift check loop started ({sage_drift_interval}s interval)")
        except Exception as e:
            print(f"   Schema Sage drift scheduler failed to start: {e}")

    # --- Startup recovery: re-queue pending schema crawls ----------------------
    if settings.SCHEMA_CRAWL_STARTUP_RECOVER and settings.PLATFORM_DB_URL:
        try:
            from app.services.connection_sync import startup_recovery
            from app.core.platform_db import get_platform_db as _get_pdb_recovery
            asyncio.create_task(startup_recovery(_get_pdb_recovery()))
            print("   Schema crawl startup recovery task queued")
        except Exception as e:
            print(f"   Schema crawl recovery failed to queue (non-fatal): {e}")

    # --- Portal scheduler (HIVA Agent recurring reports) ----------------------
    if settings.PLATFORM_DB_URL:
        try:
            from app.services.portal_scheduler import initialize_portal_scheduler, recover_schedules
            from app.core.platform_db import get_platform_db as _get_pdb_portal
            initialize_portal_scheduler()
            asyncio.create_task(recover_schedules(_get_pdb_portal()))
            print("   Portal scheduler started (schedule recovery queued)")
        except Exception as e:
            print(f"   Portal scheduler failed to start (non-fatal): {e}")

    if not settings.INTERNAL_BRIDGE_SECRET:
        print(
            "   WARNING: INTERNAL_BRIDGE_SECRET is not set — "
            "POST /internal/connections/sync will return 503. "
            "Set this to the same value as chatbot_platform INTERNAL_BRIDGE_SECRET."
        )

    yield

    # Shutdown
    print("Shutting down Admin Chat Service...")
    await database_service.close()
    print("   Database connection pool closed")

    # Close all org DB pools
    try:
        mgr = get_connection_manager()
        await mgr.evict_all()
        print("   Org DB pools closed")
    except Exception:
        pass

    # Close platform metadata DB
    await close_platform_db()
    print("   Platform metadata DB closed")

    # Close Redis
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache:
            await cache.close()
            print("   Redis cache closed")
    except Exception:
        pass

    # Stop briefing scheduler
    try:
        from app.core.briefing import get_briefing_scheduler
        scheduler = get_briefing_scheduler()
        if scheduler:
            scheduler.shutdown()
            print("   Briefing scheduler stopped")
    except Exception:
        pass


# Create FastAPI app
app = FastAPI(
    title="Hiva Admin Chat API",
    description="Natural language to SQL analytics for internal staff",
    version="2.1.0",
    lifespan=lifespan
)

# Add custom exception handler for validation errors to help debug
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    """Log validation errors with full details for debugging"""
    logger.error(
        f"Validation error on {request.method} {request.url.path}: {exc.errors()}"
    )
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors(), "body": exc.body if hasattr(exc, 'body') else None}
    )

# RC1 review (docs/platform/RC1-REVIEW.md §1): normalizes every other route's error response into
# the same {"code", "message", "details"} shape orchestrator's capability API already uses,
# without touching any of this service's existing `raise HTTPException(...)` call sites. Kept
# below the RequestValidationError handler above — that one stays the more specific match for its
# own exception type and fires first regardless of registration order (FastAPI/Starlette resolve
# by exception-type MRO, not by the order handlers are registered).
from shared.middleware.error_handling import register_error_handlers

register_error_handlers(app)

# ---------------------------------------------------------------------------
# Chatbot Platform Proxy Middleware
# ---------------------------------------------------------------------------
# The Cloudflare tunnel routes api.hiva.chat → port 8001 (this service).
# Paths that belong to the chatbot platform (port 8400) are forwarded here.
# Paths owned by this service (agency connections, insights, admin chat, v2)
# are passed through normally.
_PLATFORM_PREFIXES = (
    "/api/v1/chatbots",
    "/api/v1/chat",
    "/api/v1/widget",
    "/api/v1/organizations",
    "/api/v1/analytics",
    "/api/v1/agency/auth",
    "/api/v1/agency/chatbots",
    "/api/v1/agency/documents",
    "/api/v1/agent",
    "/api/v1/health",
)
_PLATFORM_URL = "http://127.0.0.1:8400"
_proxy_client = httpx.AsyncClient(base_url=_PLATFORM_URL, timeout=90.0)


from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as StarletteRequest

_MAX_BODY_SIZE = 1_048_576  # 1 MB


class ContentSizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject requests whose body exceeds _MAX_BODY_SIZE bytes (returns 413)."""

    async def dispatch(self, request: StarletteRequest, call_next):
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > _MAX_BODY_SIZE:
            return Response(
                content=b'{"detail":"Request body too large (max 1 MB)"}',
                status_code=413,
                media_type="application/json",
            )
        return await call_next(request)


class RemoveServerHeaderMiddleware(BaseHTTPMiddleware):
    """Strip the uvicorn 'server' header from every response."""

    async def dispatch(self, request: StarletteRequest, call_next):
        response = await call_next(request)
        if "server" in response.headers:
            del response.headers["server"]
        return response


class PlatformProxyMiddleware(BaseHTTPMiddleware):
    """Forward chatbot-platform paths to port 8400."""

    async def dispatch(self, request: StarletteRequest, call_next):
        path = request.url.path
        if any(path == p or path.startswith(p + "/") or path.startswith(p + "?")
               for p in _PLATFORM_PREFIXES):
            qs = f"?{request.url.query}" if request.url.query else ""
            target = f"{path}{qs}"
            body = await request.body()
            # Strip hop-by-hop headers that must not be forwarded
            fwd_headers = {
                k: v for k, v in request.headers.items()
                if k.lower() not in ("host", "content-length", "transfer-encoding", "connection")
            }
            try:
                resp = await _proxy_client.request(
                    method=request.method,
                    url=target,
                    headers=fwd_headers,
                    content=body,
                )
                # Strip hop-by-hop response headers
                resp_headers = {
                    k: v for k, v in resp.headers.items()
                    if k.lower() not in ("transfer-encoding", "connection", "keep-alive")
                }
                return Response(
                    content=resp.content,
                    status_code=resp.status_code,
                    headers=resp_headers,
                    media_type=resp.headers.get("content-type"),
                )
            except Exception as exc:
                logger.error("Platform proxy error: %s", exc)
                return Response(
                    content=b'{"detail":"Platform service unavailable"}',
                    status_code=503,
                    media_type="application/json",
                )
        return await call_next(request)


# Add proxy middleware BEFORE CORS so CORS headers are applied to proxied responses too
app.add_middleware(PlatformProxyMiddleware)

# Body size guard (1 MB) — applied after proxy so upstream size limits are still respected
app.add_middleware(ContentSizeLimitMiddleware)

# Strip uvicorn 'server' header
app.add_middleware(RemoveServerHeaderMiddleware)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Audit middleware for v2 endpoints
if settings.ENABLE_STATE_ISOLATION:
    from app.api.middleware import AuditMiddleware
    app.add_middleware(AuditMiddleware)

# Include routers

# Agency org-DB endpoints  (Phase 0–4)
# Auth is RS256 JWT issued by Port 8400 — no token-exchange endpoint.
from app.api.v1.agency.connections import router as connections_router
from app.api.v1.agency.insights import router as insights_router
from app.api.v1.agency.chat import router as agency_chat_router
app.include_router(
    connections_router,
    prefix="/api/v1/agency/connections",
    tags=["agency-connections"],
)
app.include_router(
    insights_router,
    prefix="/api/v1/agency/insights",
    tags=["agency-insights"],
)
app.include_router(
    agency_chat_router,
    prefix="/api/v1/agency/chat",
    tags=["agency-chat"],
)

# Internal service-to-service router — NOT under /api/v1/, NOT nginx-exposed
from app.api.internal.connections import router as internal_connections_router
app.include_router(internal_connections_router)

# Schema Sage internal endpoints
from app.api.internal.schema_sage import router as internal_sage_router
app.include_router(internal_sage_router)

# Schema Sage admin + wizard endpoints
from app.api.v1.schema_sage import router as schema_sage_router
app.include_router(schema_sage_router)

# Include v2 state-isolated routes
if settings.ENABLE_STATE_ISOLATION:
    from app.api.v2.routes import router as v2_router
    app.include_router(v2_router, prefix="/api/v2", tags=["admin-v2"])

# Clinical intelligence reports (REPORTING_ENABLED flag gates the endpoint)
from app.api.v1.reports import router as reports_router
app.include_router(reports_router, prefix="/api/v1/reports", tags=["clinical-reports"])

# Portal: DHIS2 connections, schedules, exports, org registration
from app.api.v1.portal.router import portal_router
app.include_router(portal_router)

# API key management (GitHub-style personal access tokens)
from app.api.v1.keys import router as keys_router
app.include_router(keys_router, prefix="/api/keys", tags=["api-keys"])

# Include enhanced health checks and metrics
from app.api.health import router as health_router
app.include_router(health_router, tags=["health"])


@app.get("/status")
async def status():
    """Simple status endpoint for frontend polling."""
    return {"status": "running", "database_available": database_service.pool is not None}


@app.get("/")
async def root():
    """Root endpoint"""
    vanna_enabled = settings.USE_VANNA_AI and VANNA_AVAILABLE and (
        vanna_service.is_available() if vanna_service else False
    )

    # Vault status
    vault_status = "disabled"
    try:
        from app.core.vault_client import get_vault_client
        vault = get_vault_client()
        if vault:
            health = vault.health_check()
            vault_status = "connected" if health.get("connected") else "disconnected"
    except Exception:
        pass

    return {
        "service": "Hiva Admin Chat API",
        "version": "2.1.0",
        "status": "running",
        "database_available": database_service.pool is not None,
        "vanna_ai_enabled": vanna_enabled,
        "state_isolation_enabled": settings.ENABLE_STATE_ISOLATION,
        "vault": vault_status,
        "telegram_enabled": settings.TELEGRAM_ENABLED,
        "briefing_enabled": settings.BRIEFING_ENABLED,
    }


@app.get("/health")
async def health():
    """Health check endpoint"""
    health_data = {
        "status": "healthy",
        "database_available": database_service.pool is not None,
    }

    # Vault
    try:
        from app.core.vault_client import get_vault_client
        vault = get_vault_client()
        if vault:
            health_data["vault"] = vault.health_check()
        else:
            health_data["vault"] = {"connected": False, "reason": "not initialized"}
    except Exception:
        health_data["vault"] = {"connected": False, "reason": "disabled"}

    # Redis
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        health_data["redis"] = {"available": cache.is_available if cache else False}
    except Exception:
        health_data["redis"] = {"available": False}

    return health_data


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=False,
        log_level="info",
        timeout_keep_alive=300,  # Keep connections alive for 5 minutes
        timeout_graceful_shutdown=30
    )
