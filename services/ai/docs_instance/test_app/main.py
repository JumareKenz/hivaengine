"""
Simplified HIVA Engine API - For Testing Documentation Deployment
"""
import os
from fastapi import FastAPI, Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel

# Environment configuration
ENABLE_API_DOCS = os.getenv("ENABLE_API_DOCS", "false").lower() == "true"
PORT = int(os.getenv("PORT", "8002"))

print(f"=" * 60)
print(f"HIVA Engine API - Starting")
print(f"ENABLE_API_DOCS: {ENABLE_API_DOCS}")
print(f"PORT: {PORT}")
print(f"=" * 60)

# Conditional documentation URLs
docs_url = "/docs" if ENABLE_API_DOCS else None
redoc_url = "/redoc" if ENABLE_API_DOCS else None
openapi_url = "/openapi.json" if ENABLE_API_DOCS else None

# Create FastAPI app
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
    """,
    version="2.1.0",
    docs_url=docs_url,
    redoc_url=redoc_url,
    openapi_url=openapi_url,
)

# Security
security = HTTPBearer()

# Models
class LoginRequest(BaseModel):
    username: str
    password: str

class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 3600

class HealthResponse(BaseModel):
    status: str
    version: str
    docs_enabled: bool

# Endpoints
@app.get("/", tags=["Health"])
async def root():
    """Root endpoint"""
    return {
        "service": "HIVA Engine API",
        "version": "2.1.0",
        "docs_enabled": ENABLE_API_DOCS,
        "environment": "documentation" if ENABLE_API_DOCS else "production",
    }

@app.get("/api/v1/health", response_model=HealthResponse, tags=["Health"])
async def health():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "version": "2.1.0",
        "docs_enabled": ENABLE_API_DOCS,
    }

@app.post("/api/v1/admin/login", response_model=LoginResponse, tags=["Authentication"])
async def admin_login(request: LoginRequest):
    """Admin login endpoint"""
    # Demo only - in production validate against database
    if request.username == "admin" and request.password == "demo":
        return {
            "access_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.demo",
            "token_type": "bearer",
            "expires_in": 3600,
        }
    raise HTTPException(status_code=401, detail="Invalid credentials")

@app.get("/api/v1/admin/query", tags=["Admin Chat"])
async def admin_query(
    query: str,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Natural language query endpoint"""
    return {
        "success": True,
        "query": query,
        "data": [{"result": "sample data"}],
        "sql": "SELECT * FROM table",
    }

@app.get("/api/v1/agency/connections", tags=["Agency Connections"])
async def list_connections(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """List database connections"""
    return [
        {
            "id": "conn-123",
            "display_name": "Production DB",
            "status": "active",
        }
    ]

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
