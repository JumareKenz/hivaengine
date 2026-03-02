"""
API dependencies for v2 state-isolated endpoints.
API key authentication (X-API-Key header or Bearer token).
"""
import logging
from fastapi import HTTPException, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from typing import Dict, Any, Optional

from app.core.config import settings
from app.core.state_config import state_config_manager

logger = logging.getLogger("hiva.auth")

# Security schemes
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)


async def authenticate(
    api_key: Optional[str] = Security(api_key_header),
    credentials: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
) -> Dict[str, Any]:
    """
    Authenticate via API key.

    Priority:
    1. X-API-Key header
    2. Bearer token matched against ADMIN_API_KEY
    3. Development mode (no key configured — allow access)
    """
    admin_key = settings.ADMIN_API_KEY

    # Try X-API-Key header
    if api_key and admin_key and api_key == admin_key:
        return {
            "user_id": "admin",
            "auth_method": "api_key",
            "authenticated": True,
        }

    # Try bearer token as API key
    if credentials and admin_key and credentials.credentials == admin_key:
        return {
            "user_id": "admin",
            "auth_method": "bearer",
            "authenticated": True,
        }

    # Development mode: allow access if no key configured
    if not admin_key:
        return {
            "user_id": "admin",
            "auth_method": "none",
            "authenticated": True,
        }

    raise HTTPException(
        status_code=401,
        detail="Invalid or missing authentication. Provide X-API-Key header or Bearer token.",
    )


def validate_state_code(state_code: str) -> str:
    """Validate and normalize state code from path parameter"""
    code = state_code.lower().strip()
    if not state_config_manager.validate_state_code(code):
        valid_codes = ", ".join(state_config_manager.list_codes())
        raise HTTPException(
            status_code=404,
            detail=f"Unknown state code '{state_code}'. Valid codes: {valid_codes}",
        )
    return code
