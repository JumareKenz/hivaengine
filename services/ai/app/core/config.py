"""
Main HIVA AI service configuration (Groq).

This module is imported throughout the codebase as `from app.core.config import settings`.
All LLM operations now use Groq API for consistency and reliability.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, List
import warnings

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings

# Load a shared .env from the ai/ directory (if present).
app_root = Path(__file__).parent.parent.parent  # .../ai/app -> .../ai
env_path = app_root / ".env"
if env_path.exists():
    load_dotenv(env_path)
else:
    load_dotenv()


class Settings(BaseSettings):
    """HIVA AI Service Configuration (Groq)."""

    # Service configuration
    SERVICE_NAME: str = "hiva-ai"
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    ALLOWED_ORIGINS: list[str] = [
        "https://hiva.chat",
        "https://api.hiva.chat",
        "http://localhost:3000",
        "http://localhost:5173",
        "https://hiva-two.vercel.app",
    ]

    # Groq LLM Configuration (primary)
    OPENROUTER_API_KEY: Optional[str] = None  # Required — set in .env
    OPENROUTER_BASE_URL: str = "https://api.groq.com/openai/v1"

    # Deprecated: Groq legacy alias — kept as fallback until fully removed
    GROQ_API_KEY: Optional[str] = None  # Deprecated: use OPENROUTER_API_KEY
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"  # Deprecated alias

    # LLM model configuration
    GROQ_MODELS: List[str] = [
        "openai/gpt-oss-120b",  # Primary
    ]
    GROQ_TIMEOUT_SECONDS: int = 60
    GROQ_MAX_RETRIES: int = 3
    GROQ_TEMPERATURE: float = 0.2
    GROQ_MAX_TOKENS: int = 2000

    # Legacy configuration (deprecated)
    LLM_API_URL: Optional[str] = None  # Deprecated
    LLM_MODEL: str = "openai/gpt-oss-120b"
    LLM_API_KEY: Optional[str] = None  # Deprecated: use OPENROUTER_API_KEY
    LLM_TIMEOUT_SECONDS: int = 60
    TEMPERATURE: float = 0.2

    # Embeddings / RAG configuration
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    RAG_CHUNK_SIZE: int = 900
    RAG_CHUNK_OVERLAP: int = 120
    RAG_DEFAULT_TOP_K: int = 5

    # Vector store configuration
    STATE_KB_VECTOR_STORE: str = "chroma"

    # Qdrant configuration
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333

    # Long-term memory configuration
    MEMORY_SALT: str = "hiva-memory-salt-2024"  # For hashing user IDs
    MEMORY_RETENTION_DAYS: int = 90

    # PostgreSQL for state configs
    POSTGRES_URL: Optional[str] = None

    # Shared LLM client migration flag — DISABLED by default. When True,
    # providers_rag/generator.py's GroundedGenerator._call_llm() delegates to
    # shared.llm.SharedLLMClient (adds provider fallback + retry-on-timeout +
    # circuit breaker; today this method has none of those, single provider,
    # bare `raise Exception` on failure) instead of its own raw httpx call.
    # Same pattern as admin_chat/chatbot_platform's USE_SHARED_LLM_CLIENT.
    # See /root/.claude/plans/splendid-conjuring-dream.md.
    USE_SHARED_LLM_CLIENT: bool = False

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "allow"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._validate_and_warn()

    @property
    def effective_llm_api_key(self) -> Optional[str]:
        """Return the active LLM API key: Groq takes priority over deprecated legacy keys."""
        return self.OPENROUTER_API_KEY or self.GROQ_API_KEY or self.LLM_API_KEY

    @property
    def effective_llm_base_url(self) -> str:
        """Return the active LLM base URL."""
        return self.OPENROUTER_BASE_URL

    def _validate_and_warn(self):
        """Validate configuration and emit deprecation warnings."""
        key = self.OPENROUTER_API_KEY or self.GROQ_API_KEY or self.LLM_API_KEY
        if not key:
            raise ValueError(
                "OPENROUTER_API_KEY is required. "
                "Please set OPENROUTER_API_KEY in your environment."
            )

        if self.GROQ_API_KEY and not self.OPENROUTER_API_KEY:
            warnings.warn(
                "GROQ_API_KEY is deprecated. Please set OPENROUTER_API_KEY instead.",
                DeprecationWarning,
                stacklevel=2,
            )

        # Warn about deprecated settings
        if self.LLM_API_URL and "localhost" in self.LLM_API_URL:
            warnings.warn(
                "LLM_API_URL pointing to localhost is deprecated. "
                "Using Groq configuration. "
                "Please remove LLM_API_URL from your environment.",
                DeprecationWarning,
                stacklevel=2
            )


settings = Settings()
