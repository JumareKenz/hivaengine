# HIVA AI Backend — Claimify AI Vet Endpoint Investigation & Implementation Plan

**Date**: 2026-06-16  
**Prepared by**: Senior Backend Architect  
**Objective**: Design and plan a production-ready `/vet/claim` endpoint for Claimify's AI-assisted claims vetting

---

## PART 1: INVESTIGATION FINDINGS

### 1.1 Framework & Runtime

**Primary Service**: `chatbot_platform` (Port 8400)  
**Framework**: FastAPI 0.109.0+  
**Runtime**: Python 3.12, Uvicorn (native deployment, 2 workers)  
**Deployment**: Native processes via systemd (NOT Docker)

**File**: `/opt/hiva/services/ai/chatbot_platform/main.py`

```python
app = FastAPI(
    title="HIVA Chatbot Platform",
    description="Multi-tenant chatbot lifecycle management with RAG-powered Q&A",
    version="1.0.0",
    lifespan=lifespan,
)
```

### 1.2 Project Structure

```
/opt/hiva/services/ai/chatbot_platform/
├── app/
│   ├── api/
│   │   ├── internal/         # Service-to-service endpoints
│   │   ├── public/           # Unauthenticated public endpoints
│   │   └── v1/               # Main API routes
│   │       ├── router.py     # Aggregates all v1 routers
│   │       ├── agency.py     # State health admin endpoints
│   │       ├── health.py     # Health check pattern
│   │       ├── connections.py # DB connection management
│   │       └── query.py      # Query execution endpoints
│   ├── core/
│   │   ├── config.py         # PlatformSettings (Pydantic)
│   │   ├── database.py       # AsyncPG engine + sessions
│   │   ├── security.py       # 3-tier auth (public/org/platform)
│   │   ├── exceptions.py     # Custom exception classes
│   │   └── connection_manager.py # Dynamic org DB connections
│   ├── models/               # SQLAlchemy models
│   ├── schemas/              # Pydantic request/response models
│   ├── services/             # Business logic
│   └── middleware/           # Rate limiting, logging
├── alembic/                  # Database migrations
├── requirements.txt
└── main.py
```

**Key Pattern**: All API routers aggregate in `app/api/v1/router.py`, which is included in `main.py` as:

```python
from app.api.v1.router import api_router
app.include_router(api_router)  # Mounts at /api/v1
```

### 1.3 Authentication Patterns

**File**: `app/core/security.py`

The codebase implements **3-tier authentication**:

#### Tier 1: Public (No Auth)
- Used for: Widget queries, public chatbot access
- Identifies by: Chatbot slug in request body
- Example: `/api/v1/query` (public chatbot queries)

#### Tier 2: Org Admin (X-API-Key Header)
- Used for: Organization management, analytics
- Method: SHA-256 hashed API keys stored in `api_keys` table
- Lookup: `ApiKey.key_hash` → `Organization.id`
- Dependency: `get_current_org(api_key: str = Depends(api_key_header))`

```python
async def get_current_org(
    api_key: Optional[str] = Depends(api_key_header),
    db: AsyncSession = Depends(get_db),
) -> Organization:
    if not api_key:
        raise HTTPException(status_code=401, detail="Missing X-API-Key header")
    
    key_hash = hash_api_key(api_key)
    result = await db.execute(
        select(ApiKey).where(ApiKey.key_hash == key_hash, ApiKey.is_active.is_(True))
    )
    db_key = result.scalar_one_or_none()
    
    if not db_key:
        raise HTTPException(status_code=401, detail="Invalid API key")
    
    # Check expiry, update last_used_at, return org
```

#### Tier 3: Platform Admin (X-Platform-Key Header)
- Used for: System administration, cross-org operations
- Method: Direct comparison against `settings.PLATFORM_ADMIN_KEY`
- Dependency: `require_platform_admin(platform_key: str = Depends(platform_key_header))`

**Secondary Auth**: RS256 JWT (issued by Vault Transit for `/agency` endpoints)
- Public key path: `/opt/hiva/keys/jwt-public.pem`
- Used in `app/api/v1/agency.py` for state health admin logins
- Migration: Also accepts legacy UUID bearer tokens until `JWT_UUID_COMPAT_UNTIL`

**Recommendation for `/vet/claim`**: Use **Tier 2 (X-API-Key)** with a dedicated API key issued to Claimify. This follows the existing pattern for external system integration and provides:
- Auditable requests (key → org_id tracking)
- Easy rotation (disable old key, issue new)
- No JWT complexity (Claimify doesn't need Vault integration)

### 1.4 Database Access

**Platform Database** (chatbot_platform):
- **Connection String**: `postgresql+asyncpg://hiva:hiva_secret@localhost:5432/chatbot_platform`
- **Engine**: SQLAlchemy 2.0 async (`create_async_engine`)
- **Session**: `async_sessionmaker` with `AsyncSession`
- **File**: `app/core/database.py`

```python
engine = create_async_engine(
    settings.DATABASE_URL,
    pool_size=10,
    max_overflow=20,
    pool_timeout=30,
    pool_pre_ping=True,
    echo=settings.DEBUG,
)

async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

async def get_db() -> AsyncSession:
    async with async_session() as session:
        try:
            yield session
        finally:
            await session.close()
```

**Organization Databases** (multi-tenant):
- **Connection Registry**: `org_db_connections` table in `hiva_db`
- **Connection Manager**: `app/core/connection_manager.py`
- **Encryption**: AES-256-GCM via `app/core/credential_crypto.py`
- **Drivers**: `asyncpg` (PostgreSQL), `aiomysql` (MySQL), `motor` (MongoDB)
- **Pattern**: Each org can register external databases (e.g., claims database)

**Access Pattern**:

```python
from app.core.connection_manager import get_connection_manager

async def query_org_database(org_id: UUID, sql: str):
    manager = get_connection_manager()
    conn = await manager.get_connection(org_id=org_id, db_type="postgresql")
    result = await conn.fetch(sql)
    return result
```

**Key Observation**: The system already supports **dynamic multi-tenant database connections**. Claims data likely lives in organization-specific databases registered in `org_db_connections`.

### 1.5 Database Schema Analysis

**Platform Schema** (`chatbot_platform` database):

```
organizations              # Tenant organizations (states, health schemes)
api_keys                   # Hashed API keys for org authentication
org_db_connections         # Encrypted credentials for org databases
chatbots                   # Chatbot configs
documents, document_chunks # RAG knowledge base
conversations, messages    # Chat history
```

**Organization Schema** (`hiva_db` database — Port 8001 metadata):

```
orgs                      # Organization registry
org_db_connections        # Encrypted connection strings to org databases
org_schema_cache          # Cached table/column metadata
dhis2_*_cache            # DHIS2 integration caches
sage_*                   # Schema Sage (NL-to-SQL AI) metadata
query_audit_log          # Query history
```

**Claims Schema** (inferred from org DB connections):
- **Location**: Organization-specific databases (e.g., KADWDC Production, SABS MongoDB)
- **Access**: Via `org_db_connections` registry
- **Tables** (typical claims schema — needs confirmation):
  - `claims` — claim header (enrollee, date, status)
  - `claim_items` / `claim_services` — line items (service code, drug code, quantity, price)
  - `enrollees` / `members` — beneficiary details (plan, eligibility)
  - `plans` — insurance plan definitions
  - `tariffs` / `pricing` — approved service/drug prices
  - `drugs` / `drug_catalog` — drug formulary with flags (generic/branded, restrictions)
  - `services` / `service_catalog` — procedure/service codes

**Critical Gap**: No existing `claims` or `vetting_history` tables found in the platform database. Claims data resides in **organization-specific databases**, accessed via the `org_db_connections` registry.

### 1.6 Existing Vetting/Pricing Logic

**Search Results**: No existing claims vetting logic found in the codebase.

**Related Systems**:
1. **Schema Sage** (`admin_chat/app/services/schema_sage/`) — NL-to-SQL AI that discovers schemas
2. **Query Validation** (`admin_chat/app/services/sql_validator.py`) — SQL query safety checks
3. **Clinical Reporting** (`admin_chat/app/services/clinical_reporting.py`) — Read-only analytics

**Implication**: Vetting logic must be **built from scratch**. However, we can reuse:
- Connection manager patterns from Schema Sage
- Query execution patterns from clinical reporting
- Schema discovery from `org_schema_cache`

### 1.7 Error Handling & Response Formatting

**Pattern**: Centralized exception handling via FastAPI exception handlers

**File**: `app/core/exceptions.py`

```python
class PlatformError(Exception):
    def __init__(self, message: str, status_code: int = 500):
        self.message = message
        self.status_code = status_code
        super().__init__(message)

class DocumentProcessingError(PlatformError):
    def __init__(self, message: str):
        super().__init__(message, status_code=422)

class QuotaExceededError(PlatformError):
    def __init__(self, resource: str, limit: int):
        super().__init__(f"{resource} quota exceeded (limit: {limit})", status_code=429)
```

**Handler** (in `main.py`):

```python
@app.exception_handler(PlatformError)
async def platform_error_handler(request: Request, exc: PlatformError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message},
    )
```

**Response Schemas** (`app/schemas/common.py`, `app/schemas/agency.py`):

```python
class ErrorResponse(BaseModel):
    detail: str

class AgencyChatbotResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    status: str
```

**Standard HTTP Codes**:
- `200` — Success
- `400` — Bad request (validation error)
- `401` — Unauthorized (missing/invalid API key)
- `404` — Resource not found
- `422` — Unprocessable entity (business logic error)
- `429` — Rate limit exceeded
- `500` — Internal server error
- `502` — Upstream service error (e.g., LLM failure)
- `503` — Service unavailable (e.g., Vault down)

### 1.8 Existing External-Facing Endpoint Patterns

**Example 1**: Public Ask Gateway (`app/api/public/ask.py`)
- Unauthenticated endpoint for public chatbot queries
- Rate limiting via Redis (IP-based)
- Request validation via Pydantic
- Response streaming via SSE

**Example 2**: Agency Connections API (`app/api/v1/connections.py`)
- Org-authenticated (X-API-Key)
- CRUD for external database connections
- Encrypted credential storage
- Connection health testing

**Example 3**: Internal Bridge (`app/api/internal/credentials.py`)
- Service-to-service auth via `INTERNAL_BRIDGE_SECRET`
- Returns decrypted credentials to Port 8001
- No user-facing exposure

**Pattern Match**: `/vet/claim` should follow **Pattern 2** (Agency Connections API):
- Org-level authentication (X-API-Key)
- Business logic in `app/services/`
- Pydantic schemas in `app/schemas/`
- Router in `app/api/v1/`

### 1.9 Middleware Chain

**Order** (last added = first executed):

1. **RequestLoggerMiddleware** — Structured JSON logging with correlation_id
2. **RateLimitMiddleware** — Token bucket rate limiting (60 req/min, burst 10)
3. **CORSMiddleware** — Cross-origin requests

**File**: `app/middleware/rate_limiter.py`

```python
class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        key = request.headers.get("X-API-Key") or request.client.host if request.client else "unknown"
        
        if not _bucket.allow(key):
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please try again later."},
            )
        
        return await call_next(request)
```

**Implication**: `/vet/claim` will automatically inherit:
- Rate limiting (configurable per API key in future enhancement)
- Request logging with correlation IDs
- CORS handling

### 1.10 Dependencies & Package Management

**File**: `requirements.txt`

Key dependencies:
```
fastapi>=0.109.0
uvicorn[standard]>=0.27.0
sqlalchemy[asyncio]>=2.0.25
asyncpg>=0.29.0
aiomysql>=0.2.0
motor>=3.6.0              # MongoDB async driver
pydantic[email]>=2.5.0
pydantic-settings>=2.1.0
python-dotenv>=1.0.0
cryptography>=42.0        # AES-256-GCM encryption
redis>=5.0.0
httpx>=0.26.0             # HTTP client for LLM APIs
prometheus-fastapi-instrumentator>=6.1.0
python-json-logger>=2.0.7
```

**No new packages required** for basic vetting logic. Optional enhancements:
- `pandas>=2.0.0` — Data manipulation for complex calculations
- `numpy>=1.24.0` — Vectorized operations
- `scikit-learn>=1.3.0` — ML-based anomaly detection (future)

---

## PART 2: IMPLEMENTATION PLAN

### 2.1 Endpoint Design

#### 2.1.1 Request Schema

**Endpoint**: `POST /api/v1/vet/claim`

**Headers**:
```http
X-API-Key: cp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
Content-Type: application/json
```

**Request Body** (`app/schemas/vetting.py`):

```python
from pydantic import BaseModel, Field, field_validator
from uuid import UUID
from typing import Optional

class VetClaimRequest(BaseModel):
    """Request to vet a claim."""
    
    claim_id: str = Field(
        ...,
        description="Claim ID from Claimify system",
        min_length=1,
        max_length=100,
    )
    
    org_id: Optional[UUID] = Field(
        None,
        description="Organization ID (optional — inferred from API key if omitted)",
    )
    
    connection_id: Optional[UUID] = Field(
        None,
        description="Database connection ID (optional — uses primary connection if omitted)",
    )
    
    options: Optional[VettingOptions] = Field(
        default_factory=lambda: VettingOptions(),
        description="Vetting configuration options",
    )
    
    @field_validator("claim_id")
    @classmethod
    def validate_claim_id(cls, v: str) -> str:
        # Sanitize to prevent SQL injection
        if not v.replace("-", "").replace("_", "").isalnum():
            raise ValueError("claim_id must be alphanumeric (plus - and _)")
        return v


class VettingOptions(BaseModel):
    """Configuration for vetting checks."""
    
    enable_price_check: bool = True
    enable_dosage_check: bool = True
    enable_eligibility_check: bool = True
    enable_drug_flag_check: bool = True
    
    price_tolerance_percent: float = Field(
        default=10.0,
        ge=0.0,
        le=100.0,
        description="Allowed price variance as percentage",
    )
    
    include_ai_recommendation: bool = Field(
        default=True,
        description="Generate AI summary recommendation",
    )
```

#### 2.1.2 Response Schema

**Success Response** (HTTP 200):

```python
from typing import List, Optional
from datetime import datetime
from enum import Enum

class VettingStatus(str, Enum):
    APPROVED = "approved"
    FLAGGED = "flagged"
    REJECTED = "rejected"

class CheckStatus(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"

class CheckResult(BaseModel):
    """Individual vetting check result."""
    
    check_name: str
    status: CheckStatus
    message: str
    details: Optional[dict] = None


class VetClaimResponse(BaseModel):
    """Claim vetting result."""
    
    claim_id: str
    overall_status: VettingStatus
    confidence_score: float = Field(ge=0.0, le=1.0)
    
    checks: List[CheckResult]
    
    claim_summary: dict = Field(
        description="Extracted claim details (enrollee, services, totals)",
    )
    
    ai_recommendation: Optional[str] = Field(
        None,
        description="AI-generated summary and recommendation",
    )
    
    metadata: VettingMetadata


class VettingMetadata(BaseModel):
    """Vetting process metadata."""
    
    vetted_at: datetime
    processing_time_ms: int
    vetting_engine_version: str = "1.0.0"
    checks_enabled: List[str]
```

**Example Response**:

```json
{
  "claim_id": "CLM-2026-12345",
  "overall_status": "flagged",
  "confidence_score": 0.72,
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "warn",
      "message": "2 of 5 items exceed tariff by >10%",
      "details": {
        "flagged_items": [
          {
            "item_id": "ITEM-001",
            "service_code": "SVC-123",
            "claimed_price": 15000,
            "tariff_price": 12000,
            "variance_percent": 25.0
          }
        ]
      }
    },
    {
      "check_name": "eligibility_check",
      "status": "pass",
      "message": "Enrollee is active and plan covers all services"
    },
    {
      "check_name": "drug_flag_check",
      "status": "fail",
      "message": "1 restricted drug requires prior authorization",
      "details": {
        "flagged_drugs": [
          {
            "drug_code": "DRG-456",
            "drug_name": "Expensive Biologic",
            "flag": "REQUIRES_PRIOR_AUTH",
            "reason": "Tier 3 specialty drug"
          }
        ]
      }
    }
  ],
  "claim_summary": {
    "enrollee_id": "ENR-789",
    "enrollee_name": "John Doe",
    "plan": "Gold Plus",
    "total_claimed": 45000,
    "service_count": 5,
    "drug_count": 2
  },
  "ai_recommendation": "⚠️ FLAGGED: Price variance on 2 items requires review. Prior authorization missing for specialty drug DRG-456. Recommend: Adjuster review for price negotiation and verify PA documentation.",
  "metadata": {
    "vetted_at": "2026-06-16T14:30:45.123Z",
    "processing_time_ms": 237,
    "vetting_engine_version": "1.0.0",
    "checks_enabled": ["price_comparison", "eligibility_check", "drug_flag_check", "dosage_validation"]
  }
}
```

#### 2.1.3 Error Responses

**400 Bad Request** (Validation Error):
```json
{
  "detail": "claim_id: must be alphanumeric"
}
```

**401 Unauthorized** (Missing/Invalid API Key):
```json
{
  "detail": "Invalid API key"
}
```

**404 Not Found** (Claim Not Found):
```json
{
  "detail": "Claim CLM-2026-12345 not found in database"
}
```

**422 Unprocessable Entity** (Business Logic Error):
```json
{
  "detail": "Claim CLM-2026-12345 is already finalized and cannot be vetted"
}
```

**429 Rate Limit Exceeded**:
```json
{
  "detail": "Rate limit exceeded. Please try again later."
}
```

**500 Internal Server Error**:
```json
{
  "detail": "Database connection failed"
}
```

**503 Service Unavailable** (Database Unavailable):
```json
{
  "detail": "Organization database is currently unreachable"
}
```

### 2.2 Authentication & Security

#### 2.2.1 Authentication Mechanism

**Chosen Method**: X-API-Key Header (Tier 2 Org Admin)

**Implementation**:

```python
# app/api/v1/vetting.py

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_org
from app.models.organization import Organization
from app.schemas.vetting import VetClaimRequest, VetClaimResponse

router = APIRouter(prefix="/vet", tags=["vetting"])

@router.post("/claim", response_model=VetClaimResponse)
async def vet_claim(
    request: VetClaimRequest,
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    """
    Vet a claim using AI-assisted validation checks.
    
    Requires X-API-Key header authentication.
    """
    # Implementation...
```

**API Key Issuance** (for Claimify):

```sql
-- Run in chatbot_platform database
INSERT INTO api_keys (organization_id, key_hash, name, is_active)
VALUES (
    '<claimify-org-uuid>',
    sha256('cp_<generated-token>'),
    'Claimify Claims Vetting Integration',
    true
);
```

**Key Rotation Process**:
1. Generate new key via `/api/v1/organizations/{id}/api-keys` (platform admin endpoint)
2. Provide new key to Claimify via secure channel
3. Claimify updates configuration
4. Deactivate old key after grace period

#### 2.2.2 Rate Limiting

**Current Default**: 60 requests/minute, burst 10 (inherited from `RateLimitMiddleware`)

**Recommendation**: 
- **Initial**: Use default limits
- **Production**: Implement per-org rate limits via Redis

```python
# Future enhancement: app/services/rate_limiter.py

async def get_org_rate_limit(org_id: UUID) -> Tuple[int, int]:
    """Fetch org-specific rate limits from Redis or DB."""
    # Default: 60 rpm, burst 10
    # Premium orgs: 300 rpm, burst 50
    pass
```

#### 2.2.3 IP Allowlisting

**Recommendation**: Optional firewall-level allowlisting

**Implementation**:
- Add to nginx config (Port 80/443 → 8400 proxy)
- OR: Custom middleware for application-level filtering

```python
# app/middleware/ip_allowlist.py (optional)

ALLOWED_IPS = {
    "claimify": ["203.0.113.10", "203.0.113.11"],
}

class IPAllowlistMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        client_ip = request.client.host if request.client else "unknown"
        
        # Only check for /vet/* endpoints
        if request.url.path.startswith("/api/v1/vet"):
            if client_ip not in ALLOWED_IPS.get("claimify", []):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "IP not allowed"},
                )
        
        return await call_next(request)
```

**Decision**: Start without IP allowlisting (simpler deployment), add if required by security audit.

### 2.3 Data Retrieval Logic

#### 2.3.1 Table Dependencies

**Required Data** (typical claims schema):

| Entity | Table(s) | Columns Needed |
|--------|----------|----------------|
| Claim Header | `claims` | `claim_id`, `enrollee_id`, `claim_date`, `total_amount`, `status` |
| Line Items | `claim_items`, `claim_services` | `item_id`, `service_code`, `drug_code`, `quantity`, `unit_price`, `days_supply`, `dosage` |
| Enrollee | `enrollees`, `members` | `enrollee_id`, `plan_id`, `status`, `enrollment_date`, `termination_date` |
| Plan | `plans`, `benefit_plans` | `plan_id`, `plan_name`, `coverage_rules` |
| Tariff | `tariffs`, `pricing`, `service_pricing` | `service_code`, `approved_price`, `effective_date` |
| Drug Catalog | `drugs`, `drug_catalog`, `formulary` | `drug_code`, `drug_name`, `is_generic`, `requires_auth`, `restrictions` |

#### 2.3.2 Query Sequence

**File**: `app/services/vetting_engine.py`

```python
from typing import Dict, List, Optional
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.connection_manager import get_connection_manager
from app.schemas.vetting import VetClaimRequest

class VettingEngine:
    """Core claims vetting logic."""
    
    async def vet_claim(
        self,
        request: VetClaimRequest,
        org_id: UUID,
        db: AsyncSession,
    ) -> Dict:
        """Execute vetting checks on a claim."""
        
        # Step 1: Get org database connection
        manager = get_connection_manager()
        conn = await manager.get_connection(
            org_id=org_id,
            connection_id=request.connection_id,
        )
        
        # Step 2: Fetch claim header
        claim = await self._fetch_claim_header(conn, request.claim_id)
        if not claim:
            raise ClaimNotFoundError(request.claim_id)
        
        # Step 3: Fetch claim line items
        items = await self._fetch_claim_items(conn, request.claim_id)
        
        # Step 4: Fetch enrollee and plan
        enrollee = await self._fetch_enrollee(conn, claim["enrollee_id"])
        plan = await self._fetch_plan(conn, enrollee["plan_id"])
        
        # Step 5: Fetch pricing tariffs (batch query)
        service_codes = [item["service_code"] for item in items if item.get("service_code")]
        tariffs = await self._fetch_tariffs(conn, service_codes)
        
        # Step 6: Fetch drug catalog (batch query)
        drug_codes = [item["drug_code"] for item in items if item.get("drug_code")]
        drugs = await self._fetch_drugs(conn, drug_codes)
        
        # Step 7: Execute vetting checks
        results = await self._run_vetting_checks(
            claim=claim,
            items=items,
            enrollee=enrollee,
            plan=plan,
            tariffs=tariffs,
            drugs=drugs,
            options=request.options,
        )
        
        return results
    
    async def _fetch_claim_header(self, conn, claim_id: str) -> Optional[Dict]:
        """Query: SELECT * FROM claims WHERE claim_id = :claim_id"""
        sql = """
            SELECT claim_id, enrollee_id, claim_date, total_amount, status
            FROM claims
            WHERE claim_id = :claim_id
        """
        result = await conn.fetchone(sql, {"claim_id": claim_id})
        return dict(result) if result else None
    
    async def _fetch_claim_items(self, conn, claim_id: str) -> List[Dict]:
        """Query: SELECT * FROM claim_items WHERE claim_id = :claim_id"""
        sql = """
            SELECT item_id, claim_id, service_code, drug_code,
                   quantity, unit_price, days_supply, dosage
            FROM claim_items
            WHERE claim_id = :claim_id
        """
        results = await conn.fetch(sql, {"claim_id": claim_id})
        return [dict(row) for row in results]
    
    async def _fetch_enrollee(self, conn, enrollee_id: str) -> Optional[Dict]:
        """Query: SELECT * FROM enrollees WHERE enrollee_id = :enrollee_id"""
        sql = """
            SELECT enrollee_id, plan_id, status, enrollment_date, termination_date
            FROM enrollees
            WHERE enrollee_id = :enrollee_id
        """
        result = await conn.fetchone(sql, {"enrollee_id": enrollee_id})
        return dict(result) if result else None
    
    async def _fetch_plan(self, conn, plan_id: str) -> Optional[Dict]:
        """Query: SELECT * FROM plans WHERE plan_id = :plan_id"""
        sql = """
            SELECT plan_id, plan_name, coverage_rules
            FROM plans
            WHERE plan_id = :plan_id
        """
        result = await conn.fetchone(sql, {"plan_id": plan_id})
        return dict(result) if result else None
    
    async def _fetch_tariffs(self, conn, service_codes: List[str]) -> Dict[str, Dict]:
        """Batch query: SELECT * FROM tariffs WHERE service_code IN (...)"""
        if not service_codes:
            return {}
        
        placeholders = ", ".join([f":code{i}" for i in range(len(service_codes))])
        sql = f"""
            SELECT service_code, approved_price, effective_date
            FROM tariffs
            WHERE service_code IN ({placeholders})
              AND effective_date <= CURRENT_DATE
            ORDER BY effective_date DESC
        """
        params = {f"code{i}": code for i, code in enumerate(service_codes)}
        results = await conn.fetch(sql, params)
        
        # Return latest tariff per service_code
        tariff_map = {}
        for row in results:
            code = row["service_code"]
            if code not in tariff_map:
                tariff_map[code] = dict(row)
        
        return tariff_map
    
    async def _fetch_drugs(self, conn, drug_codes: List[str]) -> Dict[str, Dict]:
        """Batch query: SELECT * FROM drugs WHERE drug_code IN (...)"""
        if not drug_codes:
            return {}
        
        placeholders = ", ".join([f":code{i}" for i in range(len(drug_codes))])
        sql = f"""
            SELECT drug_code, drug_name, is_generic, requires_prior_auth, restrictions
            FROM drugs
            WHERE drug_code IN ({placeholders})
        """
        params = {f"code{i}": code for i, code in enumerate(drug_codes)}
        results = await conn.fetch(sql, params)
        
        return {row["drug_code"]: dict(row) for row in results}
```

**Key Decisions**:
1. **Batch Queries**: Fetch all tariffs/drugs in 2 queries (not N queries) for performance
2. **Latest Tariff**: Use `ORDER BY effective_date DESC` + deduplication to get current pricing
3. **Connection Pooling**: Reuse existing `DynamicConnectionManager` from Schema Sage

### 2.4 Vetting Logic Architecture

#### 2.4.1 Check Modules

**Pattern**: Modular, testable check functions

**File Structure**:

```
app/services/vetting/
├── __init__.py
├── engine.py              # VettingEngine orchestrator
├── checks/
│   ├── __init__.py
│   ├── price_check.py     # Price comparison logic
│   ├── dosage_check.py    # Dosage/frequency/days validation
│   ├── eligibility_check.py  # Enrollee status + plan coverage
│   └── drug_flag_check.py    # Drug restrictions + prior auth
└── models.py              # Internal data models
```

#### 2.4.2 Check Implementations

**Price Comparison** (`app/services/vetting/checks/price_check.py`):

```python
from typing import Dict, List
from app.schemas.vetting import CheckResult, CheckStatus

def check_price_variance(
    items: List[Dict],
    tariffs: Dict[str, Dict],
    tolerance_percent: float = 10.0,
) -> CheckResult:
    """Compare claimed prices against approved tariffs."""
    
    flagged_items = []
    
    for item in items:
        service_code = item.get("service_code")
        if not service_code:
            continue
        
        claimed_price = float(item.get("unit_price", 0))
        tariff = tariffs.get(service_code)
        
        if not tariff:
            # No tariff found — flag as warning
            flagged_items.append({
                "item_id": item["item_id"],
                "service_code": service_code,
                "claimed_price": claimed_price,
                "issue": "NO_TARIFF",
            })
            continue
        
        approved_price = float(tariff["approved_price"])
        variance_percent = ((claimed_price - approved_price) / approved_price) * 100
        
        if variance_percent > tolerance_percent:
            flagged_items.append({
                "item_id": item["item_id"],
                "service_code": service_code,
                "claimed_price": claimed_price,
                "tariff_price": approved_price,
                "variance_percent": round(variance_percent, 2),
            })
    
    if not flagged_items:
        return CheckResult(
            check_name="price_comparison",
            status=CheckStatus.PASS,
            message="All prices within tariff tolerance",
        )
    elif len(flagged_items) <= len(items) * 0.3:  # <30% flagged
        return CheckResult(
            check_name="price_comparison",
            status=CheckStatus.WARN,
            message=f"{len(flagged_items)} of {len(items)} items exceed tariff",
            details={"flagged_items": flagged_items},
        )
    else:
        return CheckResult(
            check_name="price_comparison",
            status=CheckStatus.FAIL,
            message=f"{len(flagged_items)} of {len(items)} items significantly overpriced",
            details={"flagged_items": flagged_items},
        )
```

**Dosage Validation** (`app/services/vetting/checks/dosage_check.py`):

```python
def check_dosage_validity(
    items: List[Dict],
    drugs: Dict[str, Dict],
) -> CheckResult:
    """Validate dosage, frequency, and days_supply for drug items."""
    
    flagged_items = []
    
    for item in items:
        drug_code = item.get("drug_code")
        if not drug_code:
            continue
        
        drug = drugs.get(drug_code)
        if not drug:
            flagged_items.append({
                "item_id": item["item_id"],
                "drug_code": drug_code,
                "issue": "DRUG_NOT_IN_CATALOG",
            })
            continue
        
        # Example validation: days_supply must be 1-90 for most drugs
        days_supply = item.get("days_supply", 0)
        if days_supply < 1 or days_supply > 90:
            flagged_items.append({
                "item_id": item["item_id"],
                "drug_code": drug_code,
                "days_supply": days_supply,
                "issue": "INVALID_DAYS_SUPPLY",
            })
        
        # Add more checks: quantity vs days_supply consistency, dosage ranges, etc.
    
    if not flagged_items:
        return CheckResult(
            check_name="dosage_validation",
            status=CheckStatus.PASS,
            message="All dosages and supply periods are valid",
        )
    else:
        return CheckResult(
            check_name="dosage_validation",
            status=CheckStatus.FAIL,
            message=f"{len(flagged_items)} items have invalid dosage/supply data",
            details={"flagged_items": flagged_items},
        )
```

**Eligibility Check** (`app/services/vetting/checks/eligibility_check.py`):

```python
from datetime import datetime

def check_enrollee_eligibility(
    claim: Dict,
    enrollee: Dict,
    plan: Dict,
) -> CheckResult:
    """Verify enrollee is active and services are covered by plan."""
    
    # Check 1: Enrollee status
    if enrollee["status"] != "active":
        return CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.FAIL,
            message=f"Enrollee status is '{enrollee['status']}' (not active)",
            details={"enrollee_id": enrollee["enrollee_id"]},
        )
    
    # Check 2: Enrollment period
    claim_date = datetime.fromisoformat(claim["claim_date"])
    enrollment_date = datetime.fromisoformat(enrollee["enrollment_date"])
    termination_date = enrollee.get("termination_date")
    
    if claim_date < enrollment_date:
        return CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.FAIL,
            message="Claim date is before enrollment date",
        )
    
    if termination_date:
        term_date = datetime.fromisoformat(termination_date)
        if claim_date > term_date:
            return CheckResult(
                check_name="eligibility_check",
                status=CheckStatus.FAIL,
                message="Claim date is after termination date",
            )
    
    # Check 3: Plan coverage (simplified — real logic depends on plan.coverage_rules)
    # TODO: Parse coverage_rules JSON and validate services against plan
    
    return CheckResult(
        check_name="eligibility_check",
        status=CheckStatus.PASS,
        message=f"Enrollee is active and covered by {plan['plan_name']}",
    )
```

**Drug Flag Check** (`app/services/vetting/checks/drug_flag_check.py`):

```python
def check_drug_restrictions(
    items: List[Dict],
    drugs: Dict[str, Dict],
) -> CheckResult:
    """Check for restricted drugs requiring prior authorization."""
    
    flagged_drugs = []
    
    for item in items:
        drug_code = item.get("drug_code")
        if not drug_code:
            continue
        
        drug = drugs.get(drug_code)
        if not drug:
            continue
        
        if drug.get("requires_prior_auth"):
            flagged_drugs.append({
                "drug_code": drug_code,
                "drug_name": drug["drug_name"],
                "flag": "REQUIRES_PRIOR_AUTH",
                "reason": drug.get("restrictions", "Specialty drug"),
            })
        
        # Add more checks: off-label use, quantity limits, step therapy, etc.
    
    if not flagged_drugs:
        return CheckResult(
            check_name="drug_flag_check",
            status=CheckStatus.PASS,
            message="No restricted drugs found",
        )
    else:
        return CheckResult(
            check_name="drug_flag_check",
            status=CheckStatus.FAIL,
            message=f"{len(flagged_drugs)} restricted drugs require documentation",
            details={"flagged_drugs": flagged_drugs},
        )
```

#### 2.4.3 AI Recommendation

**LLM Integration** (optional — using existing Groq client):

```python
# app/services/vetting/ai_recommender.py

import httpx
from app.core.config import settings

async def generate_ai_recommendation(
    claim_summary: Dict,
    check_results: List[CheckResult],
) -> str:
    """Generate human-readable AI recommendation."""
    
    # Build prompt
    prompt = f"""You are a claims adjudication assistant. Review this claim vetting result and provide a concise recommendation.

Claim Summary:
- Enrollee: {claim_summary.get('enrollee_name')}
- Total Claimed: ${claim_summary.get('total_claimed')}
- Services: {claim_summary.get('service_count')}

Check Results:
"""
    
    for check in check_results:
        prompt += f"- {check.check_name}: {check.status.upper()} — {check.message}\n"
    
    prompt += "\nProvide a 2-3 sentence recommendation for the claims adjuster. Use emojis for status (✅/⚠️/❌)."
    
    # Call Groq LLM
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{settings.OPENROUTER_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            json={
                "model": settings.OPENROUTER_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.3,
                "max_tokens": 200,
            },
            timeout=10.0,
        )
        response.raise_for_status()
        result = response.json()
        return result["choices"][0]["message"]["content"]
```

**Decision**: Include AI recommendation as **optional** (default enabled, can be disabled via `options.include_ai_recommendation = false`).

### 2.5 File & Folder Structure

**New Files**:

```
/opt/hiva/services/ai/chatbot_platform/
├── app/
│   ├── api/
│   │   └── v1/
│   │       ├── vetting.py                      # NEW: Vetting router
│   │       └── router.py                       # MODIFIED: Include vetting router
│   ├── schemas/
│   │   └── vetting.py                          # NEW: Request/response schemas
│   ├── services/
│   │   └── vetting/
│   │       ├── __init__.py                     # NEW
│   │       ├── engine.py                       # NEW: VettingEngine orchestrator
│   │       ├── ai_recommender.py               # NEW: LLM integration
│   │       ├── models.py                       # NEW: Internal data models
│   │       └── checks/
│   │           ├── __init__.py                 # NEW
│   │           ├── price_check.py              # NEW
│   │           ├── dosage_check.py             # NEW
│   │           ├── eligibility_check.py        # NEW
│   │           └── drug_flag_check.py          # NEW
│   └── core/
│       └── exceptions.py                       # MODIFIED: Add ClaimNotFoundError, etc.
└── tests/
    └── test_vetting.py                         # NEW: Unit + integration tests
```

**Modified Files**:

1. `app/api/v1/router.py` — Add vetting router:
   ```python
   from app.api.v1.vetting import router as vetting_router
   api_router.include_router(vetting_router)
   ```

2. `app/core/exceptions.py` — Add vetting exceptions:
   ```python
   class ClaimNotFoundError(PlatformError):
       def __init__(self, claim_id: str):
           super().__init__(f"Claim {claim_id} not found", status_code=404)
   
   class ClaimProcessingError(PlatformError):
       def __init__(self, claim_id: str, reason: str):
           super().__init__(f"Claim {claim_id}: {reason}", status_code=422)
   ```

### 2.6 Dependencies

**No new packages required** for MVP.

**Optional enhancements**:
- `pandas>=2.0.0` — If complex data transformations needed
- `numpy>=1.24.0` — If statistical analysis needed

**Justification**: All required functionality (async DB, HTTP, JSON, validation) is already available in `requirements.txt`.

### 2.7 Testing Approach

#### 2.7.1 Unit Tests

**File**: `tests/test_vetting.py`

```python
import pytest
from app.services.vetting.checks.price_check import check_price_variance
from app.schemas.vetting import CheckStatus

def test_price_check_pass():
    """All prices within tolerance."""
    items = [
        {"item_id": "1", "service_code": "SVC001", "unit_price": 10500},
        {"item_id": "2", "service_code": "SVC002", "unit_price": 5000},
    ]
    tariffs = {
        "SVC001": {"approved_price": 10000},
        "SVC002": {"approved_price": 5000},
    }
    
    result = check_price_variance(items, tariffs, tolerance_percent=10.0)
    
    assert result.status == CheckStatus.PASS
    assert result.check_name == "price_comparison"


def test_price_check_warn():
    """Some prices exceed tolerance."""
    items = [
        {"item_id": "1", "service_code": "SVC001", "unit_price": 15000},
        {"item_id": "2", "service_code": "SVC002", "unit_price": 5000},
    ]
    tariffs = {
        "SVC001": {"approved_price": 10000},
        "SVC002": {"approved_price": 5000},
    }
    
    result = check_price_variance(items, tariffs, tolerance_percent=10.0)
    
    assert result.status == CheckStatus.WARN
    assert len(result.details["flagged_items"]) == 1
    assert result.details["flagged_items"][0]["variance_percent"] == 50.0


@pytest.mark.asyncio
async def test_vetting_engine_integration(test_db):
    """Full vetting flow with test database."""
    # Setup test data: claims, enrollees, tariffs in test DB
    # Call VettingEngine.vet_claim()
    # Assert expected check results
    pass
```

**Test Coverage**:
- Each check function (price, dosage, eligibility, drug flags)
- Edge cases (missing data, null values, extreme prices)
- Error handling (claim not found, database errors)

#### 2.7.2 Integration Tests

**Pattern**: Use test database with sample claims data

```python
@pytest.fixture
async def test_org_connection(test_db):
    """Create a test org database connection."""
    from app.core.connection_manager import get_connection_manager
    from app.models.organization import Organization
    
    # Create test org
    org = Organization(name="Test Health Scheme")
    test_db.add(org)
    await test_db.commit()
    
    # Register test connection
    # (Use in-memory SQLite or test PostgreSQL instance)
    
    yield org.id
    
    # Cleanup
    await test_db.rollback()


@pytest.mark.asyncio
async def test_vet_claim_endpoint(test_client, test_api_key, test_org_connection):
    """Test POST /api/v1/vet/claim endpoint."""
    response = test_client.post(
        "/api/v1/vet/claim",
        headers={"X-API-Key": test_api_key},
        json={
            "claim_id": "CLM-TEST-001",
            "options": {
                "price_tolerance_percent": 10.0,
            },
        },
    )
    
    assert response.status_code == 200
    data = response.json()
    
    assert data["claim_id"] == "CLM-TEST-001"
    assert "overall_status" in data
    assert "checks" in data
    assert len(data["checks"]) > 0
```

#### 2.7.3 Manual Testing

**Test Script** (bash):

```bash
#!/bin/bash
# test_vetting_endpoint.sh

API_KEY="cp_test_key_12345"
BASE_URL="http://localhost:8400/api/v1"

echo "Testing /vet/claim endpoint..."

# Test 1: Valid claim
curl -X POST "${BASE_URL}/vet/claim" \
  -H "X-API-Key: ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "CLM-2026-12345",
    "options": {
      "price_tolerance_percent": 10.0,
      "include_ai_recommendation": true
    }
  }' | jq .

# Test 2: Invalid claim ID
curl -X POST "${BASE_URL}/vet/claim" \
  -H "X-API-Key: ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "INVALID; DROP TABLE claims;--"
  }' | jq .

# Test 3: Missing API key
curl -X POST "${BASE_URL}/vet/claim" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "CLM-2026-12345"
  }' | jq .
```

### 2.8 Risks & Open Questions

#### 2.8.1 Risks

| Risk | Impact | Mitigation |
|------|--------|------------|
| **Schema Variability** | Different orgs may use different table/column names | Use Schema Sage's `org_schema_cache` + configurable field mappings |
| **Missing Tariff Data** | Tariff table may not exist or be incomplete | Gracefully handle missing tariffs (return "NO_TARIFF" warning, don't fail) |
| **Performance** | Vetting 100+ line items could be slow | Use batch queries, consider caching tariffs in Redis |
| **Database Downtime** | Org database may be unreachable | Return 503 with retry-after header, log incident |
| **AI Hallucination** | LLM recommendation may be inaccurate | Clearly label as "AI-generated", disclaimers in documentation |
| **Rate Limit Exhaustion** | Claimify may spike traffic | Monitor usage, implement per-org quotas |

#### 2.8.2 Open Questions

**MUST ANSWER BEFORE IMPLEMENTATION**:

1. **Exact Schema Mapping**:
   - What are the actual table names for claims, tariffs, drugs in production orgs?
   - Which columns store service codes, drug codes, prices?
   - Are there foreign keys or do we rely on string IDs?
   - **Action**: Query `org_schema_cache` for KADWDC and SABS connections

2. **Claim Status Workflow**:
   - Can claims in any status be vetted, or only "submitted"/"pending"?
   - Should vetting be idempotent (can re-vet same claim)?
   - Does Claimify expect the endpoint to write results back to the DB?
   - **Decision in Spec**: Endpoint is **read-only** (analysis only), Claimify writes back

3. **Pricing Rules**:
   - Is `approved_price` the only tariff field, or are there tier-based prices?
   - How to handle bundled services or DRG-based pricing?
   - **Recommendation**: Start with simple `unit_price` vs `approved_price`, enhance later

4. **Drug Restrictions**:
   - What drug flags exist in the catalog? (`requires_prior_auth`, `step_therapy`, `quantity_limit`?)
   - How to determine if prior auth was already granted?
   - **Recommendation**: Return flags as warnings, Claimify must check PA documentation separately

5. **AI Recommendation Compliance**:
   - Are there legal restrictions on AI-generated recommendations in claims adjudication?
   - Should recommendations be logged for audit trails?
   - **Recommendation**: Include disclaimer, log all AI prompts/responses

6. **Concurrency**:
   - Can the same claim be vetted by multiple users simultaneously?
   - Should we lock claims during vetting?
   - **Decision**: No locking (stateless endpoint), conflicts resolved in Claimify

7. **Org ID Inference**:
   - Should `org_id` be inferred from API key (one key per org) or passed explicitly?
   - **Recommendation**: Infer from API key (`Organization` from `get_current_org()`)

#### 2.8.3 Schema Gap Analysis

**Known Gaps**:
1. **No vetting history table** — Cannot track past vetting results
   - **Solution**: Add optional `POST /api/v1/vet/claim/history` endpoint later
   - **Schema** (future):
     ```sql
     CREATE TABLE vetting_history (
         id UUID PRIMARY KEY,
         claim_id TEXT NOT NULL,
         org_id UUID NOT NULL,
         vetted_at TIMESTAMP NOT NULL,
         overall_status TEXT NOT NULL,
         checks JSONB NOT NULL,
         ai_recommendation TEXT,
         FOREIGN KEY (org_id) REFERENCES organizations(id)
     );
     ```

2. **No rate limit overrides** — All API keys share same limit
   - **Solution**: Add `api_keys.rate_limit_rpm` column (future enhancement)

3. **No connection health check** — Endpoint fails if org DB is down
   - **Solution**: Check `org_db_connections.last_tested_at` before querying

---

## Implementation Checklist

### Phase 1: Core Vetting Logic (Week 1)

- [ ] Create `app/schemas/vetting.py` with request/response models
- [ ] Create `app/services/vetting/engine.py` with data fetching logic
- [ ] Implement `app/services/vetting/checks/price_check.py`
- [ ] Implement `app/services/vetting/checks/eligibility_check.py`
- [ ] Add unit tests for check functions
- [ ] Add `ClaimNotFoundError` to `app/core/exceptions.py`

### Phase 2: Endpoint & Integration (Week 1-2)

- [ ] Create `app/api/v1/vetting.py` router
- [ ] Integrate with `get_current_org` auth dependency
- [ ] Add vetting router to `app/api/v1/router.py`
- [ ] Test with Postman/curl against local test database
- [ ] Add integration tests

### Phase 3: Drug & Dosage Checks (Week 2)

- [ ] Implement `app/services/vetting/checks/dosage_check.py`
- [ ] Implement `app/services/vetting/checks/drug_flag_check.py`
- [ ] Add tests for drug checks
- [ ] Validate against sample production data

### Phase 4: AI Recommendation (Week 2)

- [ ] Implement `app/services/vetting/ai_recommender.py`
- [ ] Test LLM integration (Groq API)
- [ ] Add toggle for enabling/disabling AI
- [ ] Document AI disclaimers

### Phase 5: Production Readiness (Week 3)

- [ ] Generate API key for Claimify org
- [ ] Deploy to staging environment
- [ ] Load test with 100 concurrent requests
- [ ] Security review (SQL injection, auth bypass)
- [ ] Documentation (API spec, integration guide)
- [ ] Monitor setup (Prometheus metrics, alerts)

### Phase 6: Deployment (Week 3)

- [ ] Run Alembic migrations (if new tables needed)
- [ ] Deploy to production (native uvicorn restart)
- [ ] Smoke test with real claim IDs
- [ ] Monitor for errors in first 24 hours
- [ ] Provide API key to Claimify team

---

## Success Metrics

1. **Functional**:
   - Endpoint returns 200 for valid claims
   - All 4 check types execute correctly
   - AI recommendation generated in <10 seconds
   - 0 SQL injection vulnerabilities

2. **Performance**:
   - p95 latency < 500ms for claims with ≤20 items
   - p99 latency < 2s for claims with ≤100 items
   - Throughput: ≥50 req/sec per worker

3. **Reliability**:
   - 99.9% uptime over first month
   - <1% error rate
   - Graceful degradation on DB/LLM failures

4. **Security**:
   - 0 unauthorized access incidents
   - All requests logged with correlation IDs
   - API key rotation tested successfully

---

## Next Steps

**Before Writing Code**:

1. **Schema Discovery**:
   ```sql
   -- Run in hiva_db
   SELECT schema_json FROM org_schema_cache
   WHERE conn_id IN (
       SELECT id FROM org_db_connections
       WHERE org_id = '<kadwdc-org-id>'
   )
   ORDER BY captured_at DESC LIMIT 1;
   ```

2. **Sample Data Query**:
   ```sql
   -- Run against KADWDC database
   SELECT c.claim_id, c.enrollee_id, c.total_amount,
          ci.service_code, ci.drug_code, ci.unit_price,
          e.plan_id, e.status
   FROM claims c
   JOIN claim_items ci ON c.claim_id = ci.claim_id
   JOIN enrollees e ON c.enrollee_id = e.enrollee_id
   LIMIT 5;
   ```

3. **Clarify with Claimify**:
   - Expected response time SLA
   - Peak traffic volume
   - Error handling preferences (fail fast vs. partial results)

4. **Security Review**:
   - Confirm IP allowlisting requirements
   - Agree on API key rotation schedule
   - Define incident response process

**Ready to Proceed**: Once schema mapping is confirmed and sample data validates the assumptions, implementation can begin.

---

**End of Report**
