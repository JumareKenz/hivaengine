"""
HIVA Settings Configuration

Environment-specific configuration using Pydantic BaseSettings.
Validates all required settings on startup.
"""

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class DatabaseSettings(BaseSettings):
    """Database connection settings"""
    
    # PostgreSQL (Shared - DCAL + Chatbot Platform)
    postgres_host: str = Field(default="localhost", alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, alias="POSTGRES_PORT")
    postgres_db: str = Field(default="hiva_shared", alias="POSTGRES_DB")
    postgres_user: str = Field(default="hiva", alias="POSTGRES_USER")
    postgres_password: str = Field(default="hiva_dev_password", alias="POSTGRES_PASSWORD")
    
    # MySQL (Analytics - Read Only)
    mysql_host: str = Field(default="localhost", alias="MYSQL_HOST")
    mysql_port: int = Field(default=3306, alias="MYSQL_PORT")
    mysql_db: str = Field(default="analytics", alias="MYSQL_DB")
    mysql_user: str = Field(default="hiva_readonly", alias="MYSQL_USER")
    mysql_password: str = Field(default="hiva_readonly_password", alias="MYSQL_PASSWORD")
    
    # Redis (Caching)
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    redis_max_connections: int = Field(default=50, alias="REDIS_MAX_CONNECTIONS")
    
    # Qdrant (Vector Database)
    qdrant_host: str = Field(default="localhost", alias="QDRANT_HOST")
    qdrant_port: int = Field(default=6333, alias="QDRANT_PORT")
    qdrant_collection: str = Field(default="providers", alias="QDRANT_COLLECTION")
    
    @property
    def postgres_url(self) -> str:
        """Build PostgreSQL connection URL"""
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
    
    @property
    def postgres_url_async(self) -> str:
        """Build async PostgreSQL connection URL"""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
    
    @property
    def mysql_url(self) -> str:
        """Build MySQL connection URL"""
        return (
            f"mysql+pymysql://{self.mysql_user}:{self.mysql_password}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_db}"
        )


class JWTSettings(BaseSettings):
    """JWT authentication settings"""
    
    private_key_path: Optional[str] = Field(default=None, alias="JWT_PRIVATE_KEY_PATH")
    public_key_path: Optional[str] = Field(default=None, alias="JWT_PUBLIC_KEY_PATH")
    issuer: str = Field(default="hiva-auth", alias="JWT_ISSUER")
    audience: Optional[str] = Field(default=None, alias="JWT_AUDIENCE")
    access_token_expire_minutes: int = Field(default=60, alias="JWT_ACCESS_TOKEN_EXPIRE_MINUTES")
    refresh_token_expire_hours: int = Field(default=24, alias="JWT_REFRESH_TOKEN_EXPIRE_HOURS")
    
    # Legacy JWT (backward compatibility)
    secret_key_legacy: Optional[str] = Field(default=None, alias="JWT_SECRET_KEY_LEGACY")
    
    @property
    def private_key(self) -> Optional[str]:
        """Load private key from file if path is set"""
        if self.private_key_path and Path(self.private_key_path).exists():
            return Path(self.private_key_path).read_text()
        return None
    
    @property
    def public_key(self) -> Optional[str]:
        """Load public key from file if path is set"""
        if self.public_key_path and Path(self.public_key_path).exists():
            return Path(self.public_key_path).read_text()
        return None


class SecuritySettings(BaseSettings):
    """Security and authentication settings"""
    
    # Legacy API keys (backward compatibility)
    admin_api_key: Optional[str] = Field(default=None, alias="ADMIN_API_KEY")
    platform_admin_key: Optional[str] = Field(default=None, alias="PLATFORM_ADMIN_KEY")
    
    # Migration phase
    migration_phase: str = Field(default="grace", alias="MIGRATION_PHASE")
    
    # CORS
    allowed_origins: List[str] = Field(
        default=[
            "http://localhost:3000",
            "http://localhost:5173",
            "http://localhost:8000",
        ],
        alias="ALLOWED_ORIGINS"
    )
    
    @field_validator("migration_phase")
    @classmethod
    def validate_migration_phase(cls, v: str) -> str:
        allowed = ["grace", "warning", "deprecation", "sunset"]
        if v not in allowed:
            raise ValueError(f"migration_phase must be one of {allowed}")
        return v


class LLMSettings(BaseSettings):
    """LLM and AI service settings"""

    # Groq API (primary)
    openrouter_api_key: Optional[str] = Field(default=None, alias="OPENROUTER_API_KEY")
    openrouter_base_url: str = Field(default="https://api.groq.com/openai/v1", alias="OPENROUTER_BASE_URL")
    openrouter_model: str = Field(default="openai/gpt-oss-120b", alias="OPENROUTER_MODEL")
    # Lighter/faster sibling model for TaskType.EXTRACTION-tier calls (closed-set classification,
    # structured param extraction) that don't need the heavy reasoning model — see
    # app/providers/model_router.py's ModelRouter._client_for(). Same provider/key/base_url as
    # above, just a smaller model id. Unset (default) means EXTRACTION silently falls back to the
    # same model as REASONING — safe, behavior-preserving default.
    openrouter_model_fast: Optional[str] = Field(default=None, alias="OPENROUTER_MODEL_FAST")

    # Deprecated Groq legacy aliases — kept as fallback aliases
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    groq_base_url: str = Field(default="https://api.groq.com/openai/v1", alias="GROQ_BASE_URL")
    groq_model: str = Field(default="openai/gpt-oss-120b", alias="GROQ_MODEL")
    
    # RunPod (optional)
    runpod_api_key: Optional[str] = Field(default=None, alias="RUNPOD_API_KEY")
    runpod_base_url: str = Field(default="", alias="RUNPOD_BASE_URL")
    runpod_model: str = Field(default="", alias="RUNPOD_MODEL")

    # AWS Bedrock (optional — e.g. Claude via Bedrock, used today only by
    # chatbot_platform/app/services/vetting/llm.py's private BedrockLLMClient).
    # Credentials come from the standard AWS env vars / instance role, not
    # from settings, so only the model id and region live here.
    bedrock_model_id: Optional[str] = Field(default=None, alias="BEDROCK_MODEL_ID")
    bedrock_region: str = Field(default="us-east-1", alias="AWS_REGION")

    # Temperature and parameters
    temperature: float = Field(default=0.1, alias="TEMPERATURE")
    max_tokens: int = Field(default=2000, alias="MAX_TOKENS")
    timeout: int = Field(default=300, alias="LLM_TIMEOUT")


class FeatureFlags(BaseSettings):
    """Feature flag settings"""
    
    enable_state_isolation: bool = Field(default=True, alias="ENABLE_STATE_ISOLATION")
    enable_audit_logging: bool = Field(default=True, alias="ENABLE_AUDIT_LOGGING")
    enable_telegram_alerts: bool = Field(default=False, alias="ENABLE_TELEGRAM_ALERTS")
    enable_morning_briefing: bool = Field(default=False, alias="ENABLE_MORNING_BRIEFING")
    enable_distributed_tracing: bool = Field(default=False, alias="ENABLE_DISTRIBUTED_TRACING")


class TelegramSettings(BaseSettings):
    """Telegram alerting settings"""
    
    bot_token: Optional[str] = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    webhook_url: Optional[str] = Field(default=None, alias="TELEGRAM_WEBHOOK_URL")
    enabled: bool = Field(default=False, alias="TELEGRAM_ENABLED")


class MonitoringSettings(BaseSettings):
    """Monitoring and observability settings"""
    
    # Logging
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: str = Field(default="json", alias="LOG_FORMAT")
    
    # Prometheus
    prometheus_enabled: bool = Field(default=True, alias="PROMETHEUS_ENABLED")
    prometheus_port: int = Field(default=9090, alias="PROMETHEUS_PORT")
    
    # Jaeger tracing
    jaeger_enabled: bool = Field(default=False, alias="JAEGER_ENABLED")
    jaeger_endpoint: str = Field(default="http://localhost:14268/api/traces", alias="JAEGER_ENDPOINT")
    
    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        allowed = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
        v_upper = v.upper()
        if v_upper not in allowed:
            raise ValueError(f"log_level must be one of {allowed}")
        return v_upper


class ServiceSettings(BaseSettings):
    """Service-specific settings"""
    
    service_name: str = Field(default="hiva-service", alias="SERVICE_NAME")
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")
    debug: bool = Field(default=False, alias="DEBUG")
    reload: bool = Field(default=False, alias="UVICORN_RELOAD")
    
    # Workers (0 = auto)
    workers: int = Field(default=0, alias="WORKERS")


class HIVASettings(BaseSettings):
    """
    Main HIVA settings class combining all setting categories.
    
    Environment variables take precedence over defaults.
    Required settings will cause validation error if missing.
    """
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Allow extra fields from .env
    )
    
    # Service info
    service: ServiceSettings = ServiceSettings()
    
    # Databases
    database: DatabaseSettings = DatabaseSettings()
    
    # Authentication
    jwt: JWTSettings = JWTSettings()
    security: SecuritySettings = SecuritySettings()
    
    # AI/LLM
    llm: LLMSettings = LLMSettings()
    
    # Features
    features: FeatureFlags = FeatureFlags()
    
    # Integrations
    telegram: TelegramSettings = TelegramSettings()
    
    # Monitoring
    monitoring: MonitoringSettings = MonitoringSettings()
    
    def validate_critical_settings(self) -> List[str]:
        """
        Validate critical settings are configured.
        
        Returns:
            List of error messages for missing critical settings
        """
        errors = []
        
        # Check database connectivity info
        if not self.database.postgres_password:
            errors.append("POSTGRES_PASSWORD is required")
        
        # Check JWT configuration
        if not self.jwt.public_key and not self.jwt.secret_key_legacy:
            errors.append("Either JWT_PUBLIC_KEY_PATH or JWT_SECRET_KEY_LEGACY must be set")
        
        # Check LLM configuration
        if not (self.llm.openrouter_api_key or self.llm.groq_api_key):
            errors.append("OPENROUTER_API_KEY is required for LLM functionality")
        
        return errors
    
    def startup_check(self, fail_fast: bool = True) -> bool:
        """
        Perform startup validation.
        
        Args:
            fail_fast: If True, raise exception on validation error
            
        Returns:
            True if all checks pass
            
        Raises:
            RuntimeError: If fail_fast=True and validation fails
        """
        errors = self.validate_critical_settings()
        
        if errors:
            for error in errors:
                logger.error(f"Configuration error: {error}")
            
            if fail_fast:
                raise RuntimeError(
                    f"Configuration validation failed with {len(errors)} errors. "
                    "Check logs for details."
                )
            return False
        
        logger.info("Configuration validation passed")
        return True


@lru_cache()
def get_settings() -> HIVASettings:
    """
    Get cached settings instance.
    
    Uses lru_cache to avoid re-reading environment on every call.
    
    Returns:
        HIVASettings instance
    """
    return HIVASettings()


def reload_settings() -> HIVASettings:
    """
    Force reload of settings from environment.
    
    Useful for testing or when environment variables change.
    
    Returns:
        New HIVASettings instance
    """
    get_settings.cache_clear()
    return get_settings()


# Convenience properties for backward compatibility
# These allow accessing settings directly (e.g., settings.database_url)
class HIVASettingsCompat(HIVASettings):
    """Extended settings with convenience properties"""
    
    @property
    def database_url(self) -> str:
        return self.database.postgres_url
    
    @property
    def async_database_url(self) -> str:
        return self.database.postgres_url_async
    
    @property
    def redis_url(self) -> str:
        return self.database.redis_url
    
    @property
    def service_name(self) -> str:
        return self.service.service_name
    
    @property
    def debug(self) -> bool:
        return self.service.debug


def create_settings_with_validation() -> HIVASettingsCompat:
    """
    Create settings and perform startup validation.
    
    Use this in application startup code.
    
    Returns:
        Validated HIVASettingsCompat instance
        
    Raises:
        RuntimeError: If configuration is invalid
    """
    settings = HIVASettingsCompat()
    settings.startup_check(fail_fast=True)
    return settings
