"""
HIVA Engine API - FastAPI Application with Swagger/OpenAPI Documentation

This module provides the main FastAPI application with interactive Swagger UI
documentation. It integrates all API endpoints for:

- Admin Chat with DB: Natural language to SQL analytics
- Agency Self-Service: Organization database management
- Chatbot Management: Multi-tenant chatbot lifecycle
- Health Monitoring: Kubernetes-compatible probes

Usage:
    uvicorn main_swagger:app --host 0.0.0.0 --port 8001 --reload

Documentation URLs:
    - Swagger UI: http://localhost:8001/docs
    - ReDoc: http://localhost:8001/redoc
    - OpenAPI JSON: http://localhost:8001/openapi.json
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("hiva.api")

# ============================================================================
# LIFESPAN MANAGEMENT
# ============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown handlers."""
    logger.info("=" * 60)
    logger.info("HIVA Engine API Starting...")
    logger.info("=" * 60)
    
    # Startup logic
    logger.info("Service: HIVA Engine v2.1.0")
    logger.info("Environment: %s", app.state.environment if hasattr(app.state, 'environment') else 'development')
    
    # Load OpenAPI spec
    openapi_path = Path(__file__).parent / "openapi.yaml"
    if openapi_path.exists():
        with open(openapi_path) as f:
            app.state.openapi_spec = yaml.safe_load(f)
        logger.info("OpenAPI specification loaded successfully")
    else:
        logger.warning("OpenAPI spec not found at %s", openapi_path)
        app.state.openapi_spec = None
    
    yield
    
    # Shutdown logic
    logger.info("HIVA Engine API shutting down...")


# ============================================================================
# FASTAPI APPLICATION
# ============================================================================

app = FastAPI(
    title="HIVA Engine API",
    description="Healthcare Intelligence & Analytics Platform",
    version="2.1.0",
    docs_url=None,  # Disable default docs - we'll create custom ones
    redoc_url=None,  # Disable default redoc - we'll create custom ones
    openapi_url="/openapi.json",
    lifespan=lifespan,
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Configure appropriately for production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Security scheme
security = HTTPBearer()

# ============================================================================
# CUSTOM DOCUMENTATION ENDPOINTS
# ============================================================================

@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html():
    """Custom Swagger UI with enhanced styling."""
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="HIVA Engine API - Swagger UI",
        swagger_js_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.9.0/swagger-ui-bundle.js",
        swagger_css_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.9.0/swagger-ui.css",
        swagger_favicon_url="/favicon.ico",
        oauth2_redirect_url="/docs/oauth2-redirect",
        init_oauth={
            "clientId": "hiva-api-client",
            "appName": "HIVA Engine API",
            "usePkceWithAuthorizationCodeGrant": True,
        },
    )


@app.get("/redoc", include_in_schema=False)
async def redoc_html():
    """ReDoc documentation interface."""
    return get_redoc_html(
        openapi_url="/openapi.json",
        title="HIVA Engine API - ReDoc",
        redoc_js_url="https://cdn.jsdelivr.net/npm/redoc@2.1.3/bundles/redoc.standalone.js",
        redoc_favicon_url="/favicon.ico",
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
        function run () {
            var oauth2 = window.opener.swaggerUIRedirectOauth2;
            var sentState = oauth2.state;
            var redirectUrl = oauth2.redirectUrl;
            var isValid = oauth2.auth.schema.get("flow") === "implicit";
            
            function process() {
                var hash = window.location.hash;
                var query = window.location.search;
                
                if (isValid) {
                    window.opener.processOAuthCode(window.location);
                } else {
                    window.opener.onOAuthComplete(window.location);
                }
                window.close();
            }
            
            if (document.readyState !== 'loading') {
                process();
            } else {
                document.addEventListener('DOMContentLoaded', function () {
                    process();
                });
            }
        }
    </script>
    """


# ============================================================================
# OPENAPI CUSTOMIZATION
# ============================================================================

def custom_openapi():
    """Generate custom OpenAPI schema with additional metadata."""
    if app.openapi_schema:
        return app.openapi_schema
    
    openapi_schema = get_openapi(
        title="HIVA Engine API",
        version="2.1.0",
        description="""
        # HIVA Engine - Healthcare Intelligence & Analytics Platform
        
        ## Overview
        
        HIVA Engine is a production-grade healthcare analytics platform that enables:
        
        - **Natural Language to SQL**: Ask questions in plain English
        - **Multi-State Support**: Isolated data environments for Nigerian states
        - **Enterprise Security**: AES-256-GCM encryption, PII redaction
        - **Vector RAG**: Document retrieval augmented generation
        
        ## Authentication
        
        All endpoints require JWT Bearer authentication:
        ```
        Authorization: Bearer <your-jwt-token>
        ```
        
        ## Rate Limiting
        
        API requests are rate-limited per organization. Check response headers:
        - `X-RateLimit-Limit`: Maximum requests
        - `X-RateLimit-Remaining`: Remaining requests
        - `X-RateLimit-Reset`: Reset time in seconds
        
        ## Support
        
        For support, contact: support@hiva.chat
        """,
        routes=app.routes,
    )
    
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
    
    # Add external documentation
    openapi_schema["externalDocs"] = {
        "description": "Find more info here",
        "url": "https://docs.hiva.chat"
    }
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi


# ============================================================================
# HEALTH & STATUS ENDPOINTS
# ============================================================================

@app.get("/", tags=["Health"], response_model=Dict[str, Any])
async def root():
    """Root endpoint returning service information."""
    return {
        "service": "Hiva Admin Chat API",
        "version": "2.1.0",
        "status": "running",
        "database_available": True,
        "vanna_ai_enabled": True,
        "state_isolation_enabled": True,
        "vault": "connected",
        "telegram_enabled": True,
        "briefing_enabled": False,
        "documentation_urls": {
            "swagger_ui": "/docs",
            "redoc": "/redoc",
            "openapi_json": "/openapi.json"
        }
    }


@app.get("/status", tags=["Health"])
async def status():
    """Lightweight status check for frontend polling."""
    return {
        "status": "running",
        "database_available": True
    }


@app.get("/health", tags=["Health"])
async def health():
    """Comprehensive health check."""
    return {
        "status": "healthy",
        "database_available": True,
        "vault": {"connected": True},
        "redis": {"available": True}
    }


@app.get("/health/live", tags=["Health"])
async def liveness_probe():
    """Kubernetes liveness probe."""
    return {"status": "alive"}


@app.get("/health/ready", tags=["Health"])
async def readiness_probe():
    """Kubernetes readiness probe."""
    checks = {
        "database": True,
        "state_config": True,
        "groq_configured": True,
        "groq_circuit": True
    }
    all_ready = all(checks.values())
    
    return JSONResponse(
        status_code=200 if all_ready else 503,
        content={
            "status": "ready" if all_ready else "not_ready",
            "checks": checks
        }
    )


@app.get("/health/startup", tags=["Health"])
async def startup_probe():
    """Kubernetes startup probe."""
    checks = {
        "database_initialized": True,
        "states_loaded": True,
        "state_count": 9
    }
    all_started = all(v for k, v in checks.items() if isinstance(v, bool))
    
    return JSONResponse(
        status_code=200 if all_started else 503,
        content={
            "status": "started" if all_started else "starting",
            "checks": checks
        }
    )


@app.get("/metrics", tags=["Health"])
async def prometheus_metrics():
    """Prometheus-compatible metrics endpoint."""
    metrics = """# HELP hiva_chat_query_latency_seconds Query latency
# TYPE hiva_chat_query_latency_seconds histogram
hiva_chat_query_latency_seconds_bucket{org_id="example",le="0.1"} 5
hiva_chat_query_latency_seconds_bucket{org_id="example",le="0.5"} 15
hiva_chat_query_latency_seconds_bucket{org_id="example",le="1.0"} 25

# HELP hiva_llm_tokens_used_total LLM tokens used
# TYPE hiva_llm_tokens_used_total counter
hiva_llm_tokens_used_total{org_id="example",model="llama3-70b"} 15000

# HELP hiva_connections_tested_total Connection health tests
# TYPE hiva_connections_tested_total counter
hiva_connections_tested_total{status="success"} 100
hiva_connections_tested_total{status="error"} 5
"""
    return PlainTextResponse(
        content=metrics,
        media_type="text/plain; version=0.0.4; charset=utf-8"
    )


# ============================================================================
# AUTHENTICATION SCHEMAS & ENDPOINTS
# ============================================================================

class AdminLoginRequest(BaseModel):
    """Admin login request."""
    username: str = Field(..., min_length=1, description="Admin username")
    password: str = Field(..., min_length=1, description="Admin password")


class AdminLoginResponse(BaseModel):
    """Admin login response."""
    access_token: str = Field(..., description="JWT access token")
    token_type: str = Field(default="bearer", description="Token type")
    expires_in: int = Field(default=3600, description="Token expiration in seconds")


@app.post(
    "/api/v1/admin/login",
    tags=["Authentication"],
    response_model=AdminLoginResponse,
    summary="Admin login",
    description="Authenticate as admin user and receive JWT token"
)
async def admin_login(request: AdminLoginRequest):
    """Admin authentication endpoint."""
    # In production, validate credentials against database
    if request.username == "admin" and request.password == "demo_password":
        return {
            "access_token": "demo_jwt_token_here",
            "token_type": "bearer",
            "expires_in": 3600
        }
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials"
    )


# ============================================================================
# ADMIN CHAT ENDPOINTS
# ============================================================================

class AdminQueryRequest(BaseModel):
    """Natural language query request."""
    query: str = Field(..., min_length=1, max_length=2000, description="Natural language question")
    session_id: Optional[str] = Field(None, description="Optional session ID for conversation context")
    refine_query: bool = Field(False, description="Use conversation history for context")


class AdminQueryResponse(BaseModel):
    """Natural language query response."""
    success: bool
    data: Optional[List[Dict[str, Any]]] = None
    sql: Optional[str] = None
    sql_explanation: Optional[str] = None
    visualization: Optional[Dict[str, Any]] = None
    summary: Optional[str] = None
    session_id: str
    error: Optional[str] = None
    confidence: Optional[float] = None
    row_count: Optional[int] = None
    source: Optional[str] = None


@app.post(
    "/api/v1/admin/query",
    tags=["Admin Chat"],
    response_model=AdminQueryResponse,
    summary="Natural language query",
    description="Execute natural language query against analytics database"
)
async def admin_query(request: AdminQueryRequest):
    """Execute natural language to SQL query."""
    # Demo response
    return {
        "success": True,
        "data": [
            {"month": "2024-01", "claim_count": 1543, "total_amount": 45678000.50}
        ],
        "sql": "SELECT DATE_FORMAT(created_at, '%Y-%m') as month, COUNT(*) as claim_count...",
        "sql_explanation": "This query counts claims grouped by month",
        "visualization": {
            "type": "bar_chart",
            "row_count": 1
        },
        "summary": "In January 2024, 1,543 claims were submitted with a total value of ₦45,678,000.50",
        "session_id": request.session_id or "new-session-id",
        "confidence": 0.95,
        "row_count": 1,
        "source": "vanna"
    }


@app.get("/api/v1/admin/schema", tags=["Admin Chat"])
async def get_admin_schema(table_name: Optional[str] = None):
    """Get database schema information."""
    return {
        "success": True,
        "schema": {
            "tables": [
                {"name": "claims", "columns": ["id", "user_id", "amount", "status", "created_at"]},
                {"name": "users", "columns": ["id", "name", "state_id", "enrolled_at"]}
            ]
        }
    }


# ============================================================================
# AGENCY CONNECTIONS ENDPOINTS
# ============================================================================

class OrgConnectionIn(BaseModel):
    """Create connection request."""
    display_name: str = Field(..., min_length=1, max_length=255)
    db_type: str = Field(default="mysql", description="Database type")
    host: str = Field(..., min_length=1, max_length=512)
    port: int = Field(..., ge=1, le=65535)
    database_name: str = Field(..., min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1)
    ssl_mode: str = Field(default="require")
    is_primary: bool = Field(default=False)


class OrgConnectionOut(BaseModel):
    """Connection response (masked)."""
    id: str
    display_name: str
    db_type: str
    host_masked: str
    port: int
    database_name_masked: str
    username_masked: str
    password_set: bool
    ssl_mode: str
    is_primary: bool
    status: str
    created_at: str
    updated_at: str


class TestResult(BaseModel):
    """Connection test result."""
    success: bool
    latency_ms: Optional[int] = None
    message: str
    server_version: Optional[str] = None
    tables_count: Optional[int] = None


@app.get(
    "/api/v1/agency/connections",
    tags=["Agency Connections"],
    response_model=List[OrgConnectionOut],
    summary="List connections"
)
async def list_connections():
    """List all database connections for the organization."""
    return [
        {
            "id": "conn-123-uuid",
            "display_name": "Production DB",
            "db_type": "mysql",
            "host_masked": "db.zam***.gov.ng",
            "port": 3306,
            "database_name_masked": "hea***",
            "username_masked": "rea***",
            "password_set": True,
            "ssl_mode": "require",
            "is_primary": True,
            "status": "active",
            "created_at": "2024-01-15T10:00:00Z",
            "updated_at": "2024-01-15T10:00:00Z"
        }
    ]


@app.post(
    "/api/v1/agency/connections",
    tags=["Agency Connections"],
    response_model=OrgConnectionOut,
    status_code=201,
    summary="Create connection"
)
async def create_connection(conn: OrgConnectionIn):
    """Create a new database connection."""
    return {
        "id": "conn-new-uuid",
        "display_name": conn.display_name,
        "db_type": conn.db_type,
        "host_masked": f"{conn.host[:3]}***",
        "port": conn.port,
        "database_name_masked": f"{conn.database_name[:3]}***",
        "username_masked": f"{conn.username[:3]}***",
        "password_set": True,
        "ssl_mode": conn.ssl_mode,
        "is_primary": conn.is_primary,
        "status": "active",
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
    }


@app.post(
    "/api/v1/agency/connections/test",
    tags=["Agency Connections"],
    response_model=TestResult,
    summary="Test connection"
)
async def test_connection(conn: OrgConnectionIn):
    """Test database connection without saving."""
    return {
        "success": True,
        "latency_ms": 45,
        "message": "Connection successful",
        "server_version": "MySQL 8.0.35",
        "tables_count": 47
    }


@app.get(
    "/api/v1/agency/connections/{conn_id}",
    tags=["Agency Connections"],
    response_model=OrgConnectionOut,
    summary="Get connection"
)
async def get_connection(conn_id: str):
    """Get a specific connection by ID."""
    return {
        "id": conn_id,
        "display_name": "Production DB",
        "db_type": "mysql",
        "host_masked": "db.zam***.gov.ng",
        "port": 3306,
        "database_name_masked": "hea***",
        "username_masked": "rea***",
        "password_set": True,
        "ssl_mode": "require",
        "is_primary": True,
        "status": "active",
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
    }


@app.delete(
    "/api/v1/agency/connections/{conn_id}",
    tags=["Agency Connections"],
    status_code=204,
    summary="Delete connection"
)
async def delete_connection(conn_id: str):
    """Delete (archive) a connection."""
    return None


# ============================================================================
# AGENCY CHAT ENDPOINTS
# ============================================================================

class ChatQueryIn(BaseModel):
    """Agency chat query request."""
    query: str = Field(..., min_length=1, max_length=2000)
    connection_id: Optional[str] = None
    session_id: Optional[str] = None
    narrate: bool = Field(default=True)


class ChatQueryOut(BaseModel):
    """Agency chat query response."""
    success: bool
    answer: Optional[str] = None
    data: Optional[List[Dict[str, Any]]] = None
    sql_query: Optional[str] = None
    visualization_type: Optional[str] = None
    execution_ms: int
    confidence: float
    session_id: Optional[str] = None
    query_id: Optional[str] = None
    error: Optional[str] = None
    row_count: int = 0


@app.post(
    "/api/v1/agency/chat/query",
    tags=["Agency Chat"],
    response_model=ChatQueryOut,
    summary="Natural language query"
)
async def agency_chat_query(request: ChatQueryIn):
    """Execute natural language query against org database."""
    return {
        "success": True,
        "answer": "This month, 1,243 claims were approved with a total value of ₦45.6 million.",
        "data": [{"status": "approved", "count": 1243, "amount": 45678000.50}],
        "sql_query": "SELECT status, COUNT(*) as count, SUM(amount) as amount FROM claims...",
        "visualization_type": "bar_chart",
        "execution_ms": 1250,
        "confidence": 0.92,
        "session_id": request.session_id or "new-session",
        "query_id": "query-uuid",
        "row_count": 1
    }


# ============================================================================
# CHATBOT MANAGEMENT ENDPOINTS
# ============================================================================

class ChatbotCreate(BaseModel):
    """Create chatbot request."""
    name: str = Field(..., min_length=1, max_length=255)
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = None
    fallback_message: Optional[str] = None
    brand_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')
    temperature: float = Field(default=0.7, ge=0, le=2)
    min_confidence: float = Field(default=0.7, ge=0, le=1)
    domain_keywords: Optional[List[str]] = None


class ChatbotResponse(BaseModel):
    """Chatbot response."""
    id: str
    organization_id: str
    name: str
    slug: str
    status: str
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = None
    brand_color: Optional[str] = None
    temperature: float
    created_at: str
    updated_at: str


@app.get(
    "/api/v1/chatbots",
    tags=["Chatbots"],
    summary="List chatbots"
)
async def list_chatbots(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = None
):
    """List all chatbots for the organization."""
    return {
        "items": [
            {
                "id": "bot-uuid-1",
                "organization_id": "org-uuid",
                "name": "Zamfara Health Assistant",
                "slug": "zamfara-health-assistant",
                "status": status or "active",
                "temperature": 0.7,
                "created_at": "2024-01-15T10:00:00Z",
                "updated_at": "2024-01-15T10:00:00Z"
            }
        ],
        "total": 1,
        "page": page,
        "page_size": page_size,
        "pages": 1
    }


@app.post(
    "/api/v1/chatbots",
    tags=["Chatbots"],
    response_model=ChatbotResponse,
    status_code=201,
    summary="Create chatbot"
)
async def create_chatbot(bot: ChatbotCreate):
    """Create a new chatbot."""
    import uuid
    return {
        "id": str(uuid.uuid4()),
        "organization_id": "org-uuid",
        "name": bot.name,
        "slug": bot.name.lower().replace(" ", "-"),
        "status": "draft",
        "system_prompt": bot.system_prompt,
        "welcome_message": bot.welcome_message,
        "brand_color": bot.brand_color,
        "temperature": bot.temperature,
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
    }


@app.get(
    "/api/v1/chatbots/{chatbot_id}",
    tags=["Chatbots"],
    response_model=ChatbotResponse,
    summary="Get chatbot"
)
async def get_chatbot(chatbot_id: str):
    """Get a specific chatbot."""
    return {
        "id": chatbot_id,
        "organization_id": "org-uuid",
        "name": "Zamfara Health Assistant",
        "slug": "zamfara-health-assistant",
        "status": "active",
        "temperature": 0.7,
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
    }


@app.post(
    "/api/v1/chatbots/{chatbot_id}/activate",
    tags=["Chatbots"],
    response_model=ChatbotResponse,
    summary="Activate chatbot"
)
async def activate_chatbot(chatbot_id: str):
    """Activate a chatbot."""
    return {
        "id": chatbot_id,
        "organization_id": "org-uuid",
        "name": "Zamfara Health Assistant",
        "slug": "zamfara-health-assistant",
        "status": "active",
        "temperature": 0.7,
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
    }


# ============================================================================
# MAIN ENTRY POINT
# ============================================================================

if __name__ == "__main__":
    uvicorn.run(
        "main_swagger:app",
        host="0.0.0.0",
        port=8001,
        reload=True,
        log_level="info"
    )
