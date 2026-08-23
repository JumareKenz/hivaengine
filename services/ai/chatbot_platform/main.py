"""
HIVA Chatbot Platform — FastAPI application
Multi-tenant chatbot lifecycle management with RAG-powered Q&A.

Remediations in this file:
  P1-2: Lower Qdrant indexing_threshold to 500 + enable scalar quantization on startup
  P3-1: Prometheus metrics via prometheus-fastapi-instrumentator
  P3-4: Structured JSON logging (correlation_id, latency_ms per request)
"""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.database import init_db
from app.core.exceptions import PlatformError
from app.core.redis_client import init_agent_redis, close_agent_redis
from app.api.v1.router import api_router

# ── Structured JSON logging (P3-4) ───────────────────────────────────────────
from pythonjsonlogger import jsonlogger  # type: ignore[import]


def _configure_logging() -> None:
    """Replace the default formatter with a JSON formatter on the root logger."""
    handler = logging.StreamHandler()
    fmt = jsonlogger.JsonFormatter(
        fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        rename_fields={"asctime": "ts", "levelname": "level", "name": "logger"},
    )
    handler.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, settings.LOG_LEVEL))


_configure_logging()
logger = logging.getLogger(__name__)

VAULT_DEGRADED: bool = False


async def _configure_qdrant_collections() -> None:
    """
    P1-2: Lower indexing_threshold to 500 on every collection so HNSW builds
    before the collection grows to the default 10k-vector threshold.
    P4-2: Enable int8 scalar quantization (4× memory savings, <2% accuracy loss).
    """
    try:
        from qdrant_client import QdrantClient
        from qdrant_client.models import (
            OptimizersConfigDiff,
            ScalarQuantization,
            ScalarQuantizationConfig,
            ScalarType,
            QuantizationConfig,
        )
        client = QdrantClient(
            host=settings.QDRANT_HOST,
            port=settings.QDRANT_PORT,
            check_compatibility=False,
        )
        collections = [c.name for c in client.get_collections().collections]
        for name in collections:
            try:
                info = client.get_collection(name)
                coll_dim = info.config.params.vectors.size  # type: ignore[union-attr]

                # Lower indexing threshold for HNSW auto-build
                client.update_collection(
                    collection_name=name,
                    optimizer_config=OptimizersConfigDiff(indexing_threshold=500),
                )

                # Enable scalar quantization only on collections matching current model dim
                if coll_dim == settings.EMBEDDING_DIMENSION:
                    client.update_collection(
                        collection_name=name,
                        quantization_config=ScalarQuantization(
                            scalar=ScalarQuantizationConfig(
                                type=ScalarType.INT8,
                                always_ram=True,
                                quantile=0.99,
                            )
                        ),
                    )
                    logger.info(
                        "qdrant_collection_configured name=%s dim=%d indexing_threshold=500 quant=int8",
                        name, coll_dim,
                    )
                else:
                    logger.warning(
                        "qdrant_dimension_mismatch name=%s stored_dim=%d model_dim=%d "
                        "— collection queries will be skipped until re-indexed",
                        name, coll_dim, settings.EMBEDDING_DIMENSION,
                    )
            except Exception as exc:
                logger.warning("qdrant_collection_config_failed name=%s error=%s", name, exc)

        logger.info("qdrant_startup_config done collections=%d", len(collections))
    except Exception as exc:
        logger.warning("qdrant_startup_config_failed (non-fatal): %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("chatbot_platform_starting port=%d env=%s", settings.PORT, settings.ENVIRONMENT)

    if not settings.INTERNAL_BRIDGE_SECRET:
        logger.warning(
            "INTERNAL_BRIDGE_SECRET not set — "
            "GET /internal/connections/*/credentials will return 503."
        )

    # Initialize pgvector extension
    try:
        await init_db()
        logger.info("db_initialized pgvector=ready")
    except Exception as exc:
        logger.warning("db_init_warning error=%s", exc)

    # Qdrant startup configuration (P1-2, P4-2)
    await _configure_qdrant_collections()

    # Credential encryption
    try:
        from app.core.credential_crypto import init_crypto
        if settings.MASTER_ENCRYPTION_KEY:
            init_crypto(master_key_b64=settings.MASTER_ENCRYPTION_KEY)
            logger.info("credential_crypto_init mode=local_hkdf")
        elif settings.VAULT_ENABLED:
            pass
        else:
            logger.warning("MASTER_ENCRYPTION_KEY not set and VAULT_ENABLED=false")
    except Exception as exc:
        logger.warning("credential_crypto_init_failed (non-fatal): %s", exc)

    # Event emitter Redis
    try:
        from app.services.event_emitter import init_event_redis
        event_redis = init_event_redis(settings.REDIS_URL, db=settings.EVENT_REDIS_DB)
        await event_redis.ping()
        logger.info("event_redis_init db=%d", settings.EVENT_REDIS_DB)
    except Exception as exc:
        logger.warning("event_redis_unavailable — event delivery degraded: %s", exc)

    # Public-ask Redis
    if settings.PUBLIC_ASK_ENABLED:
        try:
            from app.services.public_rate_limiter import init_public_redis
            public_redis = init_public_redis()
            await public_redis.ping()
            logger.info("public_ask_redis_init db=%d", settings.PUBLIC_ASK_REDIS_DB)
        except Exception as exc:
            logger.warning("public_ask_redis_unavailable: %s", exc)

    # Vault Transit JWT signer
    if settings.VAULT_ENABLED:
        import sys
        sys.path.insert(0, "/opt/hiva/services/ai")
        from shared.auth.vault_transit_signer import configure_vault_signer
        from pathlib import Path
        pub_key = None
        try:
            pub_key = Path(settings.JWT_PUBLIC_KEY_PATH).read_text()
        except Exception:
            logger.warning("jwt_public_key_not_found path=%s", settings.JWT_PUBLIC_KEY_PATH)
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
            logger.info("vault_transit_signer_init key=%s", settings.VAULT_TRANSIT_KEY)
        except Exception as exc:
            global VAULT_DEGRADED
            VAULT_DEGRADED = True
            logger.warning("vault_connection_failed — jwt_issuance_degraded: %s", exc)
    else:
        logger.warning("VAULT_ENABLED=false — JWT issuance disabled")

    # Agent Redis + session cleanup
    try:
        redis_client = init_agent_redis()
        await redis_client.ping()
        logger.info("agent_redis_connected db=3")

        try:
            from app.core.database import async_session as _async_session
            from sqlalchemy import text as _text
            async with _async_session() as _db:
                _r = await _db.execute(_text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name='chatbots' AND column_name='agent_mode'"
                ))
                if _r.fetchone() is None:
                    logger.warning("agent_mode_column_missing — run: alembic upgrade head")
                else:
                    logger.info("agent_mode_column_confirmed")
        except Exception as exc:
            logger.warning("agent_mode_column_check_failed: %s", exc)

        from app.services.agent_engine import cleanup_expired_sessions
        asyncio.create_task(cleanup_expired_sessions(redis_client))
        logger.info("agent_session_cleanup_started interval=30min")
    except Exception as exc:
        logger.warning("agent_redis_unavailable — agentic sessions disabled: %s", exc)

    # Event retry loop
    try:
        from app.services.event_emitter import run_event_retry_loop
        asyncio.create_task(
            run_event_retry_loop(
                admin_chat_url=settings.ADMIN_CHAT_INTERNAL_URL,
                interval_seconds=settings.EVENT_RETRY_INTERVAL_SECONDS,
                max_retries=settings.EVENT_MAX_RETRIES,
            )
        )
        logger.info("event_retry_loop_started interval=%ds", settings.EVENT_RETRY_INTERVAL_SECONDS)
    except Exception as exc:
        logger.warning("event_retry_loop_start_failed: %s", exc)

    # HivaTrace per-org HIP pool idle eviction
    try:
        from app.core.hip_pool_manager import evict_idle_hip_pools_loop
        asyncio.create_task(evict_idle_hip_pools_loop())
        logger.info("hip_pool_eviction_loop_started interval=60s")
    except Exception as exc:
        logger.warning("hip_pool_eviction_loop_start_failed: %s", exc)

    yield

    logger.info("chatbot_platform_shutting_down")
    await close_agent_redis()
    for cleanup_fn in (
        ("app.services.event_emitter", "close_event_redis"),
        ("app.services.public_rate_limiter", "close_public_redis"),
    ):
        try:
            import importlib
            mod = importlib.import_module(cleanup_fn[0])
            await getattr(mod, cleanup_fn[1])()
        except Exception:
            pass

    try:
        from app.core.hip_pool_manager import get_hip_pool_manager
        await get_hip_pool_manager().evict_all()
    except Exception:
        pass


app = FastAPI(
    title="HIVA Chatbot Platform",
    description="Multi-tenant chatbot lifecycle management with RAG-powered Q&A",
    version="1.0.0",
    lifespan=lifespan,
)

# RC1 review (docs/platform/RC1-REVIEW.md §1): normalizes every route's error response into the
# same {"code", "message", "details"} shape orchestrator's capability API already uses, without
# touching any of this service's existing `raise HTTPException(...)` call sites.
import sys as _sys

if "/opt/hiva/services/ai" not in _sys.path:
    _sys.path.insert(0, "/opt/hiva/services/ai")
from shared.middleware.error_handling import register_error_handlers

register_error_handlers(app)

# ── Prometheus metrics (P3-1) ─────────────────────────────────────────────────
try:
    from prometheus_fastapi_instrumentator import Instrumentator  # type: ignore[import]
    Instrumentator(
        should_group_status_codes=True,
        should_ignore_untemplated=True,
        should_respect_env_var=False,
        excluded_handlers=["/metrics", "/health"],
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
    logger.info("prometheus_metrics_exposed endpoint=/metrics")
except ImportError:
    logger.warning("prometheus-fastapi-instrumentator not installed — /metrics unavailable")

# Middleware (last added = first executed)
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

from app.api.internal.credentials import router as internal_router
app.include_router(internal_router)

from app.api.internal.hiu import router as internal_hiu_router
app.include_router(internal_hiu_router)

from app.api.internal.agency import router as internal_agency_router
app.include_router(internal_agency_router)

from app.api.public.ask import router as public_ask_router
app.include_router(public_ask_router)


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
