"""
HIVA Engine - Documentation Instance

This is a wrapper that imports the real admin_chat app and enables documentation.
The docs instance runs on port 8002 with Swagger/ReDoc enabled.
"""
import os
import sys

# Add admin_chat to Python path
sys.path.insert(0, '/opt/hiva/services/ai/admin_chat')

# Set environment to enable docs
os.environ['ENABLE_API_DOCS'] = 'true'
os.environ['PORT'] = '8002'

# Now import and re-export the main app
# The admin_chat main.py doesn't have conditional docs, so we need to wrap it

# Import the actual FastAPI app creation
import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

# Try to import from admin_chat, fallback to standalone if that fails
try:
    from app.core.config import settings
    from app.services.database_service import database_service
    from app.core.platform_db import (
        init_platform_db,
        close_platform_db,
        is_platform_db_available,
    )
    from app.core.credential_crypto import init_crypto
    from app.core.connection_manager import init_connection_manager, get_connection_manager
    ADMIN_CHAT_AVAILABLE = True
except ImportError as e:
    print(f"Warning: Could not import admin_chat modules: {e}")
    ADMIN_CHAT_AVAILABLE = False

logger = logging.getLogger("hiva.docs")

# =============================================================================
# LIFESPAN
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan"""
    print("Starting HIVA Docs Instance...")
    print(f"   Port: 8002")
    print(f"   Docs Enabled: True")
    
    if ADMIN_CHAT_AVAILABLE:
        # Initialize minimal services for docs
        try:
            await database_service.initialize()
            print("   Database initialized")
        except Exception as e:
            print(f"   Database init error: {e}")
    
    yield
    
    print("Shutting down HIVA Docs Instance...")
    if ADMIN_CHAT_AVAILABLE:
        try:
            await database_service.close()
        except:
            pass

# =============================================================================
# FASTAPI APP WITH DOCS ENABLED
# =============================================================================

app = FastAPI(
    title="HIVA Engine API",
    description="""
    # HIVA Engine - Healthcare Intelligence & Analytics Platform
    
    ## Overview
    
    HIVA Engine is a production-grade healthcare analytics platform.
    
    ## Authentication
    
    All API endpoints require JWT Bearer authentication:
    ```
    Authorization: Bearer <your-jwt-token>
    ```
    
    ## Rate Limiting
    
    API requests are rate-limited per organization.
    """,
    version="2.1.0",
    # DOCS ENABLED HERE
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# =============================================================================
# CUSTOM OPENAPI
# =============================================================================

from fastapi.openapi.utils import get_openapi

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    
    # Add servers
    openapi_schema["servers"] = [
        {"url": "https://docs.hiva.chat", "description": "Documentation"}
    ]
    
    # Add security
    if "components" not in openapi_schema:
        openapi_schema["components"] = {}
    
    openapi_schema["components"]["securitySchemes"] = {
        "bearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "JWT token obtained from /api/v1/admin/login"
        }
    }
    openapi_schema["security"] = [{"bearerAuth": []}]
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi

# =============================================================================
# ROUTES - Import from admin_chat if available
# =============================================================================

@app.get("/", tags=["Health"])
async def root():
    return {
        "service": "HIVA Engine API",
        "version": "2.1.0",
        "docs_enabled": True,
        "environment": "documentation",
        "note": "Importing admin_chat routes..."
    }

@app.get("/api/v1/health", tags=["Health"])
async def health():
    return {"status": "healthy", "docs_enabled": True}

# Try to import actual admin routes
try:
    from app.api.v1 import admin
    app.include_router(admin.router, prefix="/api/v1", tags=["Admin"])
    print("✓ Loaded admin routes")
except Exception as e:
    print(f"✗ Could not load admin routes: {e}")

try:
    from app.api.v1.agency.connections import router as connections_router
    from app.api.v1.agency.insights import router as insights_router
    from app.api.v1.agency.chat import router as agency_chat_router
    
    app.include_router(connections_router, prefix="/api/v1/agency/connections", tags=["Agency Connections"])
    app.include_router(insights_router, prefix="/api/v1/agency/insights", tags=["Agency Insights"])
    app.include_router(agency_chat_router, prefix="/api/v1/agency/chat", tags=["Agency Chat"])
    print("✓ Loaded agency routes")
except Exception as e:
    print(f"✗ Could not load agency routes: {e}")

# Try to import health routes
try:
    from app.api.health import router as health_router
    app.include_router(health_router, tags=["Health"])
    print("✓ Loaded health routes")
except Exception as e:
    print(f"✗ Could not load health routes: {e}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8002)
