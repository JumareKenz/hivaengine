"""
HIVA Super Admin Service — Port 8600
Standalone service; shares chatbot_platform PostgreSQL DB (new tables).
"""

import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Makes `shared.hiu` (billing.py's real HIU pricing table) importable — same convention
# chatbot_platform's own main.py uses to reach the same services/ai/shared package.
if "/opt/hiva/services/ai" not in sys.path:
    sys.path.insert(0, "/opt/hiva/services/ai")

from app.core.config import settings
from app.core.database import engine
from app.core.ip_allowlist import IPAllowlistMiddleware

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("hiva.super_admin")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("HIVA Super Admin Service starting on port %d", settings.PORT)

    # Run Alembic migrations at startup
    try:
        import subprocess
        import sys
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True, text=True,
            cwd="/opt/hiva/services/ai/super_admin",
        )
        if result.returncode == 0:
            logger.info("Alembic migrations applied")
        else:
            logger.warning("Alembic migration warning: %s", result.stderr[:500])
    except Exception as e:
        logger.warning("Could not run Alembic: %s (tables may need manual migration)", e)

    # Seed default platform settings
    try:
        from app.core.database import async_session_factory
        from app.api.v1.settings import seed_default_settings
        async with async_session_factory() as db:
            await seed_default_settings(db)
        logger.info("Default platform settings seeded")
    except Exception as e:
        logger.warning("Settings seed failed (non-fatal): %s", e)

    logger.info("Super Admin API ready — http://%s:%d/api/v1/admin/auth/login",
                settings.HOST, settings.PORT)
    yield

    logger.info("Super Admin Service shutting down")
    await engine.dispose()


app = FastAPI(
    title="HIVA Super Admin API",
    description="""
## HIVA Platform Super Admin

Authenticated control plane for the HIVA Nigerian clinical AI platform.

**All routes require a valid Bearer token** (15-minute access tokens).
Obtain a token via `POST /api/v1/admin/auth/login`.

### Namespaces
- `/auth` — login, refresh, logout, admin account management
- `/users` — organization (health agency) CRUD
- `/states` — Nigerian state deployment configurations
- `/services` — systemd service health and restart
- `/rag` — Qdrant collection and document management
- `/analytics` — aggregate platform usage metrics
- `/audit` — immutable super admin action trail
- `/settings` — global platform configuration
- `/languages` — multilingual string management
- `/channels` — WhatsApp channel config per state
- `/alerts` — system health alerts
""",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/v1/admin/docs",
    redoc_url="/api/v1/admin/redoc",
    openapi_url="/api/v1/admin/openapi.json",
)

# Middleware (last added = first executed)
app.add_middleware(IPAllowlistMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID"],
)

# Routers
from app.api.v1.router import api_router
app.include_router(api_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "hiva-super-admin"}


@app.get("/")
def root():
    return {
        "service": "HIVA Super Admin API",
        "version": "1.0.0",
        "docs": "/api/v1/admin/docs",
        "health": "/health",
    }


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception on %s %s: %s", request.method, request.url.path, exc,
                 exc_info=True)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
