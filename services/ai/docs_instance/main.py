"""
HIVA Engine - FastAPI Application with Conditional Documentation

This module provides the main FastAPI application with support for:
- Production mode: Docs disabled (api.hiva.chat)
- Documentation mode: Docs enabled (docs.hiva.chat)

Environment Variables:
    ENABLE_API_DOCS: Set to "true" to enable Swagger/ReDoc (docs instance)
    API_ROOT_PATH: Set to "/api/v1" for production, "" for docs instance
    DOCS_URL: URL path for Swagger UI (default: "/docs" or None)
    REDOC_URL: URL path for ReDoc (default: "/redoc" or None)
    OPENAPI_URL: URL path for OpenAPI JSON (default: "/openapi.json" or None)
"""

import logging
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPBearer

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("hiva.api")

# =============================================================================
# CONFIGURATION
# =============================================================================

# Environment-based configuration
ENABLE_API_DOCS = os.getenv("ENABLE_API_DOCS", "false").lower() == "true"
API_ROOT_PATH = os.getenv("API_ROOT_PATH", "/api/v1")
DOCS_URL = "/docs" if ENABLE_API_DOCS else None
REDOC_URL = "/redoc" if ENABLE_API_DOCS else None
OPENAPI_URL = "/openapi.json" if ENABLE_API_DOCS else None

logger.info(f"Starting HIVA Engine API")
logger.info(f"  ENABLE_API_DOCS: {ENABLE_API_DOCS}")
logger.info(f"  API_ROOT_PATH: {API_ROOT_PATH}")
logger.info(f"  DOCS_URL: {DOCS_URL}")
logger.info(f"  REDOC_URL: {REDOC_URL}")
logger.info(f"  OPENAPI_URL: {OPENAPI_URL}")


# =============================================================================
# LIFESPAN MANAGEMENT
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown handlers."""
    logger.info("=" * 60)
    logger.info("HIVA Engine API Starting...")
    logger.info("=" * 60)
    
    # Log configuration
    logger.info(f"Documentation enabled: {ENABLE_API_DOCS}")
    logger.info(f"Root path: {API_ROOT_PATH}")
    
    # Startup logic here (database connections, etc.)
    logger.info("Initializing services...")
    
    yield
    
    # Shutdown logic
    logger.info("Shutting down HIVA Engine API...")


# =============================================================================
# FASTAPI APPLICATION
# =============================================================================

def create_application() -> FastAPI:
    """
    Create and configure the FastAPI application.
    
    Documentation endpoints are conditionally enabled based on ENABLE_API_DOCS.
    """
    
    # OpenAPI metadata - always included for API spec generation
    # but only exposed when docs are enabled
    openapi_metadata = {
        "title": "HIVA Engine API",
        "description": """
        # HIVA Engine - Healthcare Intelligence & Analytics Platform
        
        ## Overview
        
        HIVA Engine is a production-grade healthcare analytics platform that enables:
        
        - **Natural Language to SQL**: Ask questions in plain English, get structured data answers
        - **Multi-State Support**: Isolated data environments for Nigerian states
        - **Enterprise Security**: AES-256-GCM encryption, PII redaction, JWT authentication
        - **Vector RAG**: Document retrieval augmented generation
        
        ## Authentication
        
        All API endpoints require JWT Bearer authentication:
        ```
        Authorization: Bearer <your-jwt-token>
        ```
        
        ## Rate Limiting
        
        API requests are rate-limited per organization. Check response headers:
        - `X-RateLimit-Limit`: Maximum requests allowed
        - `X-RateLimit-Remaining`: Remaining requests in window
        - `X-RateLimit-Reset`: Seconds until rate limit resets
        
        ## Support
        
        For support, contact: support@hiva.chat
        """,
        "version": "2.1.0",
        "terms_of_service": "https://hiva.chat/terms",
        "contact": {
            "name": "HIVA Support",
            "url": "https://hiva.chat/support",
            "email": "support@hiva.chat",
        },
        "license_info": {
            "name": "Proprietary",
            "url": "https://hiva.chat/license",
        },
    }
    
    # Tags metadata for grouping endpoints
    tags_metadata = [
        {
            "name": "Authentication",
            "description": "User authentication and token management endpoints",
        },
        {
            "name": "Admin Chat",
            "description": "Natural language queries for admin analytics (HIP database)",
        },
        {
            "name": "Agency Connections",
            "description": "Organization database connection management",
        },
        {
            "name": "Agency Chat",
            "description": "Natural language queries against organization databases",
        },
        {
            "name": "Agency Insights",
            "description": "Pre-built analytics and reporting for organization data",
        },
        {
            "name": "Chatbots",
            "description": "Chatbot lifecycle management (create, update, state transitions)",
        },
        {
            "name": "Organizations",
            "description": "Organization and agency management",
        },
        {
            "name": "Documents",
            "description": "Document upload and RAG processing",
        },
        {
            "name": "Analytics",
            "description": "Usage analytics and reporting",
        },
        {
            "name": "Health",
            "description": "Health checks, monitoring, and metrics",
        },
    ]
    
    # Create FastAPI app with conditional documentation URLs
    # When docs are disabled, these are set to None (404 on /docs, /redoc, /openapi.json)
    app = FastAPI(
        **openapi_metadata,
        openapi_tags=tags_metadata,
        lifespan=lifespan,
        # Conditional documentation URLs
        docs_url=DOCS_URL,      # None when disabled → returns 404
        redoc_url=REDOC_URL,    # None when disabled → returns 404
        openapi_url=OPENAPI_URL,  # None when disabled → returns 404
        # Root path for handling proxy prefixes
        root_path=API_ROOT_PATH if not ENABLE_API_DOCS else "",
    )
    
    # Configure CORS
    origins = os.getenv("ALLOWED_ORIGINS", "*").split(",")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    
    return app


# Create the application instance
app = create_application()


# =============================================================================
# CUSTOM DOCUMENTATION ENDPOINTS (Only mounted when docs enabled)
# =============================================================================

if ENABLE_API_DOCS:
    # Custom Swagger UI with enhanced configuration
    @app.get("/docs", include_in_schema=False)
    async def custom_swagger_ui_html():
        """Custom Swagger UI with enhanced OAuth2 support."""
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title="HIVA Engine API - Swagger UI",
            swagger_js_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.9.0/swagger-ui-bundle.js",
            swagger_css_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.9.0/swagger-ui.css",
            swagger_favicon_url="https://hiva.chat/favicon.ico",
            oauth2_redirect_url="/docs/oauth2-redirect",
            init_oauth={
                "clientId": "hiva-api-client",
                "appName": "HIVA Engine API",
                "scopeSeparator": " ",
                "scopes": ["read", "write"],
                "usePkceWithAuthorizationCodeGrant": True,
            },
        )
    
    @app.get("/docs/oauth2-redirect", include_in_schema=False)
    async def swagger_ui_redirect():
        """OAuth2 redirect handler for Swagger UI."""
        return """
        <!DOCTYPE html>
        <html lang="en-US">
        <body onload="run()">
        </body>
        </html>
        <script>
            function run() {
                var oauth2 = window.opener.swaggerUIRedirectOauth2;
                var sentState = oauth2.state;
                var redirectUrl = oauth2.redirectUrl;
                var isValid = oauth2.auth.schema.get("flow") === "implicit";
                var qp, arr;
                
                if (/code|token|error/.test(window.location.hash)) {
                    qp = window.location.hash.substring(1);
                } else {
                    qp = location.search.substring(1);
                }
                
                arr = qp.split("&");
                arr.forEach(function (v, i) {
                    var kv = v.split("=");
                    if (kv[0] === "state") {
                        if (decodeURIComponent(kv[1]) === sentState) {
                            oauth2.state = kv[1];
                        }
                    }
                });
                
                if (window.opener && window.opener.processOAuthCode) {
                    window.opener.processOAuthCode(qp);
                } else if (window.opener && window.opener.onOAuthComplete) {
                    window.opener.onOAuthComplete(qp);
                }
                
                window.close();
            }
        </script>
        """
    
    @app.get("/redoc", include_in_schema=False)
    async def redoc_html():
        """ReDoc documentation interface."""
        return get_redoc_html(
            openapi_url="/openapi.json",
            title="HIVA Engine API - ReDoc",
            redoc_js_url="https://cdn.jsdelivr.net/npm/redoc@2.1.3/bundles/redoc.standalone.js",
            redoc_favicon_url="https://hiva.chat/favicon.ico",
        )
    
    # Custom OpenAPI schema generation with correct server URLs
    def custom_openapi():
        """Generate custom OpenAPI schema with server configuration."""
        if app.openapi_schema:
            return app.openapi_schema
        
        openapi_schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        
        # Add server information for correct URL generation in Swagger
        # This ensures "Try it out" uses the correct base URL
        openapi_schema["servers"] = [
            {
                "url": "https://docs.hiva.chat",
                "description": "Documentation instance"
            }
        ]
        
        # Ensure components exists
        if "components" not in openapi_schema:
            openapi_schema["components"] = {}
        
        # Add security scheme
        openapi_schema["components"]["securitySchemes"] = {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
                "description": "JWT token obtained from /api/v1/admin/login or /api/v1/agency/auth/login"
            }
        }
        
        # Apply security globally (can be overridden per endpoint)
        openapi_schema["security"] = [{"bearerAuth": []}]
        
        app.openapi_schema = openapi_schema
        return app.openapi_schema
    
    app.openapi = custom_openapi


# =============================================================================
# API ROUTERS
# =============================================================================

# Import and include your existing routers here
# These should match your production app exactly

# Health endpoints (always included)
# from app.api.health import router as health_router
# app.include_router(health_router, tags=["Health"])

# Admin endpoints
# from app.api.v1 import admin
# app.include_router(admin.router, prefix="/api/v1", tags=["Admin Chat"])

# Agency endpoints
# from app.api.v1.agency.connections import router as connections_router
# from app.api.v1.agency.insights import router as insights_router
# from app.api.v1.agency.chat import router as agency_chat_router

# app.include_router(
#     connections_router,
#     prefix="/api/v1/agency/connections",
#     tags=["Agency Connections"],
# )
# app.include_router(
#     insights_router,
#     prefix="/api/v1/agency/insights",
#     tags=["Agency Insights"],
# )
# app.include_router(
#     agency_chat_router,
#     prefix="/api/v1/agency/chat",
#     tags=["Agency Chat"],
# )

# Example placeholder endpoints for testing
@app.get("/", tags=["Health"])
async def root():
    """Root endpoint returning service information."""
    return {
        "service": "HIVA Engine API",
        "version": "2.1.0",
        "status": "running",
        "docs_enabled": ENABLE_API_DOCS,
        "environment": "documentation" if ENABLE_API_DOCS else "production",
    }


@app.get("/api/v1/health", tags=["Health"])
async def health():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "docs_enabled": ENABLE_API_DOCS,
    }


# =============================================================================
# MAIN ENTRY POINT
# =============================================================================

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8001"))
    host = os.getenv("HOST", "0.0.0.0")
    
    uvicorn.run(
        "main:app",
        host=host,
        port=port,
        reload=os.getenv("UVICORN_RELOAD", "false").lower() == "true",
        log_level=os.getenv("LOG_LEVEL", "info"),
        workers=int(os.getenv("UVICORN_WORKERS", "1")),
    )
