"""
Chatbot Platform Configuration
Loads all settings from environment variables.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, field_validator
from typing import Optional, List
from pathlib import Path


class PlatformSettings(BaseSettings):
    """Chatbot Platform configuration."""

    # Service
    SERVICE_NAME: str = "chatbot-platform"
    ENVIRONMENT: str = Field(default="development", pattern="^(development|staging|production)$")
    LOG_LEVEL: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")
    DEBUG: bool = False
    HOST: str = "0.0.0.0"
    PORT: int = 8400

    # Database (PostgreSQL + pgvector)
    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://hiva:hiva@localhost:5432/chatbot_platform",
        description="Async PostgreSQL connection string",
    )
    DATABASE_URL_SYNC: str = Field(
        default="postgresql://hiva:hiva@localhost:5432/chatbot_platform",
        description="Sync connection string for Alembic migrations",
    )
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30

    # Redis (Celery broker + rate limiting)
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    # Authentication
    PLATFORM_ADMIN_KEY: str = Field(
        default="changeme-platform-key",
        description="Master key for platform admin operations",
    )

    # Vault — JWT signing key lives in Vault Transit (exportable=false)
    VAULT_ENABLED: bool = False
    VAULT_ADDR: str = "https://127.0.0.1:8200"
    VAULT_CACERT: Optional[str] = "/opt/vault/tls/vault-cert.pem"
    VAULT_ROLE_ID: Optional[str] = None
    VAULT_SECRET_ID: Optional[str] = None
    VAULT_TRANSIT_KEY: str = "hiva-jwt-signing"
    JWT_PUBLIC_KEY_PATH: str = "/opt/hiva/keys/jwt-public.pem"
    JWT_ISSUER: str = "hiva-auth"
    # Migration window: accept legacy UUID bearer tokens until this ISO date
    JWT_UUID_COMPAT_UNTIL: str = "2026-03-18"

    # LLM Configuration (Groq primary, RunPod fallback, Ollama local)
    GROQ_API_KEY: str = Field(default="", description="Groq API key")
    GROQ_API_URL: str = "https://api.groq.com/openai/v1"
    GROQ_MODEL: str = "llama-3.3-70b-versatile"

    RUNPOD_API_URL: str = Field(default="", description="RunPod serverless endpoint")
    RUNPOD_API_KEY: str = Field(default="", description="RunPod API key")
    RUNPOD_MODEL: str = "Qwen/Qwen2.5-7B-Instruct"

    OLLAMA_API_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3.2:3b"

    # Embedding
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    EMBEDDING_DIMENSION: int = 384

    # RAG defaults
    DEFAULT_TEMPERATURE: float = 0.1
    DEFAULT_TOP_K: int = 7
    DEFAULT_MAX_CONTEXT_DOCS: int = 5
    DEFAULT_MIN_CONFIDENCE: float = 0.5
    DEFAULT_MAX_RESPONSE_TOKENS: int = 1024

    # Qdrant vector store
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333

    # Document processing
    MAX_UPLOAD_SIZE_MB: int = 50
    CHUNK_SIZE: int = 1200
    CHUNK_OVERLAP: int = 150

    # Rate limiting
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 60
    RATE_LIMIT_BURST: int = 10

    # CORS — unified with admin_chat origins list
    ALLOWED_ORIGINS: List[str] = Field(default_factory=lambda: [
        "https://hiva.chat",
        "https://admin.hiva.chat",
        "https://api.hiva.chat",
        "https://admin-api.hiva.chat",
        "https://ai.hiva.chat",
        "https://hiva-two.vercel.app",
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:5173",
        "http://localhost:8080",
    ])

    # File storage
    UPLOAD_DIR: Path = Field(default=Path("/tmp/chatbot_platform/uploads"))

    # Org DB connection encryption
    # Set to a base64-encoded 32-byte key when Vault is not available.
    # Generate with: python3 -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
    MASTER_ENCRYPTION_KEY: Optional[str] = Field(
        default=None,
        description="Base64-encoded 32-byte key for local AES-256-GCM DEK wrapping",
    )
    VAULT_TRANSIT_ENCRYPT_KEY: str = Field(
        default="hiva-cred-encrypt",
        description="Vault Transit key name for credential DEK wrapping",
    )

    # Internal event emission to Port 8001
    ADMIN_CHAT_INTERNAL_URL: str = Field(
        default="http://localhost:8001",
        description="Internal base URL for Port 8001 (admin-chat) event notifications",
    )
    EVENT_RETRY_INTERVAL_SECONDS: int = Field(
        default=30,
        description="How often the event retry loop polls for undelivered events",
    )
    EVENT_MAX_RETRIES: int = Field(
        default=3,
        description="Max delivery attempts before an event is dead-lettered",
    )
    EVENT_REDIS_DB: int = Field(
        default=4,
        description="Redis DB index for the event emitter queue (0-15)",
    )

    # Internal service-to-service auth (Port 8400 ↔ Port 8001)
    # Must match INTERNAL_BRIDGE_SECRET in Port 8001's .env.
    INTERNAL_BRIDGE_SECRET: Optional[str] = Field(
        default=None,
        description="Shared secret for internal endpoints (/internal/*). "
                    "Must match the value set in admin-chat .env.",
    )

    @field_validator("PLATFORM_ADMIN_KEY", mode="after")
    @classmethod
    def check_platform_key(cls, v, info):
        if v == "changeme-platform-key":
            import os
            if os.getenv("ENVIRONMENT", "development") == "production":
                raise ValueError("PLATFORM_ADMIN_KEY must be changed in production")
        return v

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = PlatformSettings()
