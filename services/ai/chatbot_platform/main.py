"""
HIVA Chatbot Platform — FastAPI application
Multi-tenant chatbot lifecycle management with RAG-powered Q&A.
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.database import init_db
from app.core.exceptions import PlatformError
from app.api.v1.router import api_router

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Chatbot Platform starting on port %d ...", settings.PORT)

    # Initialize pgvector extension
    try:
        await init_db()
        logger.info("Database initialized (pgvector extension ready)")
    except Exception as e:
        logger.warning("Database initialization warning: %s", e)

    yield

    logger.info("Chatbot Platform shutting down ...")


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


@app.exception_handler(PlatformError)
async def platform_error_handler(request: Request, exc: PlatformError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message},
    )


@app.get("/")
def root():
    return {"service": "HIVA Chatbot Platform", "version": "1.0.0", "status": "running"}
