"""Super Admin Service configuration."""

from typing import List, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SuperAdminSettings(BaseSettings):
    SERVICE_NAME: str = "hiva-super-admin"
    HOST: str = "0.0.0.0"
    PORT: int = 8600
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    ENVIRONMENT: str = "production"

    # Shared chatbot_platform PostgreSQL (same DB, new tables)
    DATABASE_URL: str = "postgresql+asyncpg://hiva:hiva_secret@localhost:5432/chatbot_platform"
    DATABASE_URL_SYNC: str = "postgresql://hiva:hiva_secret@localhost:5432/chatbot_platform"
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10

    # JWT — HS256 secret; independent of Vault Transit (super admin boots without Vault)
    SUPER_ADMIN_JWT_SECRET: str = Field(
        default="change-me-super-admin-jwt-secret-min-32-chars!!",
        description="HS256 signing secret for super admin tokens (min 32 chars)",
    )
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # IP Allowlisting: comma-separated CIDRs/IPs. Empty string = allow all.
    ALLOWED_IPS: str = Field(
        default="",
        description="Comma-separated IP addresses/CIDRs allowed to reach this service. "
                    "Empty = allow all (development only).",
    )

    # Redis (DB 6 — super admin rate limiting + session revocation cache)
    REDIS_URL: str = "redis://localhost:6379/6"

    # Rate limiting for auth endpoints (requests per minute per IP)
    AUTH_RATE_LIMIT_PER_MINUTE: int = 10

    # Qdrant
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333

    # Embedding (for RAG document upload)
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    EMBEDDING_DIMENSION: int = 384

    # Internal service URLs for health checks
    MAIN_RAG_URL: str = "http://localhost:8000"
    ADMIN_CHAT_URL: str = "http://localhost:8001"
    CHATBOT_PLATFORM_URL: str = "http://localhost:8400"
    VOICE_SERVICE_URL: str = "http://localhost:8500"
    ORCHESTRATOR_URL: str = "http://localhost:8793"
    HIVA_COMPILER_URL: str = "http://localhost:8700"

    # Must match INTERNAL_BRIDGE_SECRET in chatbot_platform's .env — used to call its
    # loopback-only /internal/hiu/* endpoints (see app/api/internal/credentials.py's
    # _require_internal for the security invariants this reuses).
    INTERNAL_BRIDGE_SECRET: Optional[str] = None

    # LibreChat's Mongo (hiva_librechat_mongo) publishes no host port — this reaches it via
    # its docker bridge IP directly (the host can always route to containers on the same
    # bridge network without a published port). That IP is stable across container restarts
    # but would change if the container were ever recreated with a different network/order —
    # a real but modest fragility, acceptable for a monitoring-only read path wrapped in its
    # own error handling (see monitoring.py's hiva_ask endpoint).
    LIBRECHAT_MONGO_URI: str = "mongodb://172.20.0.3:27017"
    LIBRECHAT_MONGO_DB: str = "librechat"

    # Nginx access log path for tailing
    NGINX_ACCESS_LOG: str = "/var/log/nginx/api_hiva_chat_access.log"

    # CORS
    ALLOWED_ORIGINS: List[str] = Field(default_factory=lambda: [
        "https://admin.hiva.chat",
        "https://superadmin.hiva.chat",
        "http://localhost:3000",
        "http://localhost:3001",
    ])

    @field_validator("SUPER_ADMIN_JWT_SECRET", mode="after")
    @classmethod
    def check_jwt_secret(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError("SUPER_ADMIN_JWT_SECRET must be at least 32 characters")
        return v

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = SuperAdminSettings()
