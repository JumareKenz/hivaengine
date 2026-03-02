"""
HIVA Shared Configuration Module

Centralized configuration management using Pydantic Settings.
Validates configuration on startup and fails fast if required values are missing.

Usage:
    from shared.config import settings
    
    database_url = settings.database_url
"""

from .settings import HIVASettings, get_settings

__all__ = ["HIVASettings", "get_settings", "settings"]

# Global settings instance - use this in most cases
settings = get_settings()
