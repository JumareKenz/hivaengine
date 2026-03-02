"""
Main HIVA AI service configuration (Groq-Only).

This module is imported throughout the codebase as `from app.core.config import settings`.
All LLM operations now use Groq API exclusively for consistency and reliability.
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
    """HIVA AI Service Configuration (Groq-Only)."""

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

    # Groq-Only LLM Configuration
    GROQ_API_KEY: str  # Required - no default
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    GROQ_MODELS: List[str] = [
        "openai/gpt-oss-20b",         # Primary: GPT OSS 20B
        "openai/gpt-oss-120b",        # Fallback 1: GPT OSS 120B
        "llama-3.3-70b-versatile",    # Fallback 2: Llama
    ]
    GROQ_TIMEOUT_SECONDS: int = 60
    GROQ_MAX_RETRIES: int = 3
    GROQ_TEMPERATURE: float = 0.2
    GROQ_MAX_TOKENS: int = 2000

    # Legacy configuration (deprecated, ignored if GROQ_API_KEY is set)
    LLM_API_URL: Optional[str] = None  # Deprecated: Ollama URL
    LLM_MODEL: str = "llama-3.3-70b-versatile"  # Now refers to Groq model
    LLM_API_KEY: Optional[str] = None  # Deprecated: use GROQ_API_KEY
    LLM_TIMEOUT_SECONDS: int = 60  # Mirrored to GROQ_TIMEOUT_SECONDS
    TEMPERATURE: float = 0.2  # Mirrored to GROQ_TEMPERATURE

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

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "allow"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._validate_and_warn()

    def _validate_and_warn(self):
        """Validate configuration and emit deprecation warnings."""
        if not self.GROQ_API_KEY:
            raise ValueError(
                "GROQ_API_KEY is required. "
                "Ollama/local LLM support has been deprecated. "
                "Please set GROQ_API_KEY in your environment."
            )
        
        # Warn about deprecated settings
        if self.LLM_API_URL and "localhost" in self.LLM_API_URL:
            warnings.warn(
                "LLM_API_URL pointing to localhost is deprecated. "
                "Using Groq-only configuration. "
                "Please remove LLM_API_URL from your environment.",
                DeprecationWarning,
                stacklevel=2
            )
        
        # Sync legacy settings to Groq settings for backward compatibility
        if self.LLM_API_KEY and not self.GROQ_API_KEY:
            self.GROQ_API_KEY = self.LLM_API_KEY


settings = Settings()
