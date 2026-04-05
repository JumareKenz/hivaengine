"""
HIVA Chatbot Platform — FastAPI application
Multi-tenant chatbot lifecycle management with RAG-powered Q&A.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.database import init_db
from app.core.exceptions import PlatformError
from app.core.redis_client import init_agent_redis, close_agent_redis
from app.api.v1.router import api_router

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

VAULT_DEGRADED: bool = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Chatbot Platform starting on port %d ...", settings.PORT)

    if not settings.INTERNAL_BRIDGE_SECRET:
        logger.warning(
            "INTERNAL_BRIDGE_SECRET is not set — "
            "GET /internal/connections/*/credentials will return 503. "
            "Set this to the same value as admin-chat INTERNAL_BRIDGE_SECRET."
        )

    # Initialize pgvector extension
    try:
        await init_db()
        logger.info("Database initialized (pgvector extension ready)")
    except Exception as e:
        logger.warning("Database initialization warning: %s", e)

    # Initialize credential encryption for org DB connections
    try:
        from app.core.credential_crypto import init_crypto
        if settings.MASTER_ENCRYPTION_KEY:
            init_crypto(master_key_b64=settings.MASTER_ENCRYPTION_KEY)
            logger.info("Credential crypto initialised (local HKDF mode)")
        elif settings.VAULT_ENABLED:
            # Vault client will be used — init_crypto called after Vault init below
            pass
        else:
            logger.warning(
                "MASTER_ENCRYPTION_KEY not set and VAULT_ENABLED=false — "
                "org DB connection feature will return 503 until configured."
            )
    except Exception as exc:
        logger.warning("Credential crypto init failed (non-fatal): %s", exc)

    # Initialize event emitter Redis (DB 4)
    try:
        from app.services.event_emitter import init_event_redis
        event_redis = init_event_redis(settings.REDIS_URL, db=settings.EVENT_REDIS_DB)
        await event_redis.ping()
        logger.info("Event emitter Redis initialised (DB %d)", settings.EVENT_REDIS_DB)
    except Exception as exc:
        logger.warning("Event emitter Redis unavailable — event delivery degraded: %s", exc)

    # Initialize Vault Transit JWT signer
    if settings.VAULT_ENABLED:
        import sys
        sys.path.insert(0, "/opt/hiva/services/ai")
        from shared.auth.vault_transit_signer import configure_vault_signer
        from pathlib import Path
        pub_key = None
        try:
            pub_key = Path(settings.JWT_PUBLIC_KEY_PATH).read_text()
        except Exception:
            logger.warning("JWT public key not found at %s", settings.JWT_PUBLIC_KEY_PATH)
        try:
            configure_vault_signer(
                vault_addr=settings.VAULT_ADDR,
                role_id=settings.VAULT_ROLE_ID,
                secret_id=settings.VAULT_SECRET_ID,
                transit_key=settings.VAULT_TRANSIT_KEY,
                cacert=settings.VAULT_CACERT,
                public_key_pem=pub_key,
                issuer=settings.JWT_ISSUER,
            )
            logger.info("Vault Transit signer initialized (key=%s)", settings.VAULT_TRANSIT_KEY)
        except Exception as exc:
            global VAULT_DEGRADED
            VAULT_DEGRADED = True
            logger.warning("Vault connection failed — JWT issuance degraded: %s", exc)

        # Note: credential encryption for org DB connections uses MASTER_ENCRYPTION_KEY
        # (local HKDF), NOT Vault transit. The Port 8400 AppRole policy is scoped to
        # JWT signing only and does not grant transit/encrypt for hiva-org-* keys.
    else:
        logger.warning(
            "VAULT_ENABLED=false — JWT issuance disabled. "
            "Set VAULT_ENABLED=true and provide VAULT_ROLE_ID / VAULT_SECRET_ID."
        )

    try:
        redis_client = init_agent_redis()
        await redis_client.ping()
        logger.info("Agent Redis connected (DB 3)")

        try:
            from app.core.database import async_session as _async_session
            from sqlalchemy import text as _text
            async with _async_session() as _db:
                _result = await _db.execute(_text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name='chatbots' AND column_name='agent_mode'"
                ))
                if _result.fetchone() is None:
                    logger.warning(
                        "agent_mode column not found — run: alembic upgrade head\n"
                        "  Agent mode override (Layer 3) will default to 'auto' for all chatbots "
                        "until migration is applied."
                    )
                else:
                    logger.info("agent_mode column confirmed in chatbots table")
        except Exception as _col_exc:
            logger.warning("agent_mode column check failed (non-fatal): %s", _col_exc)

        from app.services.agent_engine import cleanup_expired_sessions
        asyncio.create_task(cleanup_expired_sessions(redis_client))
        logger.info("Agent session cleanup task started (30-minute interval)")
    except Exception as exc:
        logger.warning("Agent Redis unavailable — agentic sessions disabled: %s", exc)

    # Start event retry background task
    try:
        from app.services.event_emitter import run_event_retry_loop
        asyncio.create_task(
            run_event_retry_loop(
                admin_chat_url=settings.ADMIN_CHAT_INTERNAL_URL,
                interval_seconds=settings.EVENT_RETRY_INTERVAL_SECONDS,
                max_retries=settings.EVENT_MAX_RETRIES,
            )
        )
        logger.info(
            "Connection event retry loop started (interval=%ds)",
            settings.EVENT_RETRY_INTERVAL_SECONDS,
        )
    except Exception as exc:
        logger.warning("Event retry loop failed to start (non-fatal): %s", exc)

    yield

    logger.info("Chatbot Platform shutting down ...")
    await close_agent_redis()
    try:
        from app.services.event_emitter import close_event_redis
        await close_event_redis()
    except Exception:
        pass


app = FastAPI(
    title="HIVA Chatbot Platform",
    description="Multi-tenant chatbot lifecycle management with RAG-powered Q&A",
    version="1.0.0",
    lifespan=lifespan,
)

# Middleware (order matters: last added = first executed)
from app.middleware.request_logger import RequestLoggerMiddleware
from app.middleware.rate_limiter import RateLimitMiddleware

app.add_middleware(RequestLoggerMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routers
app.include_router(api_router)

# Internal service-to-service router — NOT under /api/v1/, NOT proxied by nginx
from app.api.internal.credentials import router as internal_router
app.include_router(internal_router)


@app.middleware("http")
async def vault_degraded_guard(request: Request, call_next):
    if VAULT_DEGRADED and request.url.path == "/api/v1/agency/login":
        return JSONResponse(
            status_code=503,
            content={"detail": "Auth service temporarily unavailable"},
        )
    return await call_next(request)


@app.exception_handler(PlatformError)
async def platform_error_handler(request: Request, exc: PlatformError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message},
    )


@app.get("/")
def root():
    return {"service": "HIVA Chatbot Platform", "version": "1.0.0", "status": "running"}
