"""
Admin Chat Configuration
Separate from RAG chatbot - uses Groq API (same as users/providers)
"""
from pydantic_settings import BaseSettings
from typing import Optional
from pathlib import Path
from dotenv import load_dotenv

# Load .env from the admin_chat service directory (absolute path, start-CWD independent)
# Path(__file__) = .../admin_chat/app/core/config.py → .parent×3 = admin_chat/
_service_dir = Path(__file__).parent.parent.parent
_env_path = _service_dir / ".env"
if _env_path.exists():
    load_dotenv(_env_path, override=False)  # env vars already in process take priority


class AdminSettings(BaseSettings):
    """Admin Chat Service Configuration"""
    
    # Service Configuration
    SERVICE_NAME: str = "hiva-admin-chat"
    HOST: str = "0.0.0.0"  # Listen on all interfaces for external access
    PORT: int = 8001  # Different port from RAG chatbot (8000)
    API_BASE_URL: str = "https://api.hiva.chat"
    
    ALLOWED_ORIGINS: list = [
        "https://hiva.chat",
        "https://portal.hiva.chat",  # Portal/DHIS2 frontend
        "https://admin.hiva.chat",
        "https://api.hiva.chat",
        "https://admin-api.hiva.chat",
        "https://ai.hiva.chat",
        "https://hiva-two.vercel.app",
        "http://localhost:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3000",
    ]
    
    # RunPod GPU LLM Configuration (Primary - for admin/vanna LLM)
    RUNPOD_API_KEY: Optional[str] = None  # Set in .env file
    RUNPOD_BASE_URL: str = "https://6j0stkh7bjoio1-8000.proxy.runpod.net/v1"  # RunPod proxy endpoint
    LLM_MODEL: str = "Qwen/Qwen2.5-7B-Instruct-GPTQ-Int4"  # Model on RunPod
    LLM_TIMEOUT: int = 300
    DEFAULT_NUM_PREDICT: int = 2000  # Higher for SQL generation
    TEMPERATURE: float = 0.1  # Lower for SQL accuracy
    
    # Groq LLM Configuration (primary — replaces OpenRouter)
    OPENROUTER_API_KEY: Optional[str] = None  # Set in .env
    OPENROUTER_BASE_URL: str = "https://api.groq.com/openai/v1"

    # Deprecated: Groq legacy alias — kept as fallback until fully removed
    GROQ_API_KEY: Optional[str] = None  # Deprecated: use OPENROUTER_API_KEY
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"  # Deprecated alias
    
    # Admin Authentication
    ADMIN_API_KEY: Optional[str] = None  # Set in .env for admin authentication
    
    # Analytics Database Configuration (PHI Data - Read-Only)
    ANALYTICS_DB_TYPE: str = "mysql"  # postgresql or mysql
    ANALYTICS_DB_HOST: Optional[str] = None  # Database host — must be set in .env; no default to prevent accidental HIP DB exposure
    ANALYTICS_DB_PORT: Optional[str] = "3306"  # MySQL default port
    ANALYTICS_DB_NAME: Optional[str] = None  # Database name (set in .env)
    ANALYTICS_DB_USER: Optional[str] = None  # Database username (set in .env)
    ANALYTICS_DB_PASSWORD: Optional[str] = None  # Database password (set in .env)
    
    # Conversation Management
    MAX_CONVERSATION_HISTORY: int = 10
    
    # MCP Migration Feature Flags
    # DISABLED: MCP mode is disabled to ensure Phase 4 validator runs
    # The validator is integrated into legacy mode and must be used for all queries
    USE_MCP_MODE: bool = False  # DISABLED - Legacy mode with validator is required
    MCP_GRADUAL_ROLLOUT: float = 0.0  # DISABLED - No MCP traffic
    MCP_FALLBACK_TO_LEGACY: bool = True  # DISABLED - MCP not in use
    
    # Vanna AI Feature Flags
    USE_VANNA_AI: bool = True  # Set to True to enable Vanna AI for SQL generation
    VANNA_FALLBACK_TO_LEGACY: bool = True  # Fallback to legacy SQL generator if Vanna fails

    # Shared LLM Client Migration Flag
    # DISABLED by default: OpenRouterClient.generate() keeps using its private
    # aiohttp + CircuitBreaker implementation. When True, it delegates to
    # shared.llm.SharedLLMClient instead (see app/services/groq_client.py).
    # Public interface and callers are unchanged either way.
    # See /root/.claude/plans/splendid-conjuring-dream.md for the rollout plan.
    USE_SHARED_LLM_CLIENT: bool = False

    # RS256 JWT verification — public key issued by Port 8400 via Vault Transit
    # Private key never enters this service; verification uses public key only.
    JWT_PUBLIC_KEY_PATH: str = "/opt/hiva/keys/jwt-public.pem"

    # V2 State Isolation Configuration
    JWT_SECRET_KEY: Optional[str] = None  # Env fallback only; prefer Vault at runtime
    STATE_CONFIG_PATH: Optional[str] = None  # Path to states.yaml (defaults to config/states.yaml)
    ENABLE_STATE_ISOLATION: bool = True  # Enable v2 state-isolated endpoints
    GROQ_PRIMARY_MODEL: Optional[str] = None  # Override Groq model for v2 (default: auto-select)
    AUDIT_LOG_ENABLED: bool = False  # Enable audit logging for v2 queries

    # HashiCorp Vault Configuration
    VAULT_URL: Optional[str] = None  # e.g. "http://vault:8200"
    VAULT_ROLE_ID: Optional[str] = None
    VAULT_SECRET_ID: Optional[str] = None
    VAULT_MOUNT_POINT: str = "secret"
    VAULT_ENABLED: bool = False  # Set True when Vault is provisioned

    # Redis Configuration
    REDIS_URL: Optional[str] = None  # Fallback; prefer Vault path hiva/redis
    REDIS_MAX_CONNECTIONS: int = 50
    REDIS_CACHE_DEFAULT_TTL: int = 3600  # 1 hour default

    # Telegram Alerting
    TELEGRAM_BOT_TOKEN: Optional[str] = None  # Fallback; prefer Vault path hiva/telegram
    TELEGRAM_WEBHOOK_URL: Optional[str] = None
    TELEGRAM_ENABLED: bool = False

    # Morning Briefing
    BRIEFING_ENABLED: bool = False
    BRIEFING_HOUR: int = 8  # 08:00
    BRIEFING_MINUTE: int = 0
    BRIEFING_TIMEZONE: str = "Africa/Lagos"

    # ── Org DB connections (plug-and-play multi-tenant) ──────────────────────
    # PostgreSQL DSN for the platform metadata DB (orgs, connections, audit log).
    # If unset, agency endpoints return 503 until configured.
    PLATFORM_DB_URL: Optional[str] = None

    # 32-byte base64-encoded key used as the HKDF master KEK when Vault
    # transit is unavailable. Generate with: python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
    MASTER_ENCRYPTION_KEY: Optional[str] = None

    # Platform master key — used ONLY for org registration via /api/v2/platform/orgs.
    # Never usable as a query API key. SHA-256 hashed before comparison.
    PLATFORM_MASTER_KEY: Optional[str] = None

    # Vault transit mount for DEK wrapping (requires VAULT_ENABLED=True)
    VAULT_TRANSIT_MOUNT: str = "transit"

    # Maximum pools kept in the DynamicConnectionManager registry per org.
    # Oldest-idle pool is evicted when limit is reached.
    MAX_POOLS_PER_ORG: int = 3

    # Seconds before an idle (unused) pool is evicted from the registry.
    POOL_IDLE_TIMEOUT_SECONDS: int = 300

    # Maximum SQL rows returned from any org DB query (hard cap appended as LIMIT).
    ORG_QUERY_MAX_ROWS: int = 1000

    # Per-org rate limits (checked against Redis sliding window).
    ORG_CHAT_RATE_LIMIT_PER_HOUR: int = 60
    ORG_INSIGHT_RATE_LIMIT_PER_HOUR: int = 20

    # Schema cache TTL in seconds (4 hours default).
    SCHEMA_CACHE_TTL_SECONDS: int = 14400

    # Whether to auto-create platform DB tables at startup (dev convenience;
    # use Alembic migrations in production).
    PLATFORM_DB_AUTO_MIGRATE: bool = True

    # ── Connection health monitor ───────────────────────────────────────────────
    # How often to run background health checks (seconds; default 4 hours).
    CONNECTION_HEALTH_CHECK_INTERVAL: int = 14400
    # Consecutive failures before setting status='error' and alerting.
    CONNECTION_HEALTH_FAILURE_THRESHOLD: int = 3

    # ── Per-org enterprise rate limits ─────────────────────────────────────────
    # Used when org.tier = 'enterprise' and no org-level override exists.
    ENTERPRISE_CHAT_RATE_LIMIT: int = 500
    ENTERPRISE_INSIGHT_RATE_LIMIT: int = 200

    # ── Intent classification for large schemas ────────────────────────────────
    # Maximum tables to include in the system prompt after intent filtering.
    INTENT_SCHEMA_MAX_TABLES: int = 12

    # ── Portal user auth (HS256 JWTs for self-registered users) ───────────────
    # Generate with: python -c "import secrets; print(secrets.token_hex(32))"
    PORTAL_JWT_SECRET: Optional[str] = None
    PORTAL_JWT_EXPIRE_MINUTES: int = 1440  # 24 hours

    # ── Email service (for report notifications) ──────────────────────────────
    # Resend (recommended - https://resend.com)
    RESEND_API_KEY: Optional[str] = None  # Get from https://resend.com/api-keys

    # SMTP fallback (Gmail, Outlook, custom)
    SMTP_HOST: Optional[str] = None  # e.g., "smtp.gmail.com" or "smtp.office365.com"
    SMTP_PORT: int = 587  # 587 for TLS, 465 for SSL
    SMTP_USER: Optional[str] = None  # Your email address
    SMTP_PASSWORD: Optional[str] = None  # App password (not regular password!)

    # From address (used by both Resend and SMTP)
    EMAIL_FROM_ADDRESS: Optional[str] = None  # e.g., "reports@hiva.chat"
    EMAIL_FROM_NAME: str = "HIVA Reports"

    # ── Integration bridge (Port 8400 ↔ Port 8001) ─────────────────────────────
    # Must match INTERNAL_BRIDGE_SECRET in chatbot_platform .env.
    INTERNAL_BRIDGE_SECRET: Optional[str] = None

    # Base URL of Port 8400 (chatbot platform) for internal credential fetch.
    PLATFORM_8400_INTERNAL_URL: str = "http://localhost:8400"

    # URL where Schema Sage onboarding hook lives (not yet deployed; fails gracefully).
    SCHEMA_SAGE_ONBOARD_URL: str = "http://localhost:8001/internal/schema-sage/onboard"

    # Re-queue pending/failed schema crawls at startup.
    SCHEMA_CRAWL_STARTUP_RECOVER: bool = True

    # ── Schema Sage ────────────────────────────────────────────────────────────
    # Qdrant URL for Schema Sage vector store (defaults to local Qdrant server).
    SAGE_QDRANT_URL: str = "http://localhost:6333"

    # Interval in seconds for periodic drift checks (default 24h; 0 = disabled).
    SAGE_DRIFT_CHECK_INTERVAL: int = 86400

    # Minimum retrieval confidence below which Sage falls back to raw schema mode.
    SAGE_MIN_RETRIEVAL_CONFIDENCE: float = 0.40

    # Whether to auto-trigger Schema Sage onboarding on new connection crawl.
    SAGE_AUTO_ONBOARD: bool = True

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "allow"  # Allow extra fields from shared .env


settings = AdminSettings()


