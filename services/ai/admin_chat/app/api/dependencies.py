"""
API dependencies for v2 state-isolated endpoints.
API key authentication (X-API-Key header or Bearer token).
Also accepts RS256 JWT tokens issued by the chatbot platform (Port 8400).
"""
import logging
from pathlib import Path
from fastapi import HTTPException, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from typing import Dict, Any, Optional

from app.core.config import settings
from app.core.state_config import state_config_manager

logger = logging.getLogger("hiva.auth")

# Security schemes
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)

# Load RS256 public key once (same key used by v1 agency auth)
def _load_public_key() -> str:
    path = Path(settings.JWT_PUBLIC_KEY_PATH)
    if path.exists():
        return path.read_text()
    return ""

_RS256_PUBLIC_KEY = _load_public_key()
if _RS256_PUBLIC_KEY:
    logger.info("RS256 public key loaded for v2 auth fallback")
else:
    logger.warning("RS256 public key not found — org JWT auth disabled for v2 routes")


def _try_rs256_jwt(token: str) -> Optional[Dict[str, Any]]:
    """Try to validate token as an RS256 org JWT. Returns auth dict or None."""
    if not _RS256_PUBLIC_KEY:
        return None
    try:
        import jwt as pyjwt
        payload = pyjwt.decode(
            token,
            _RS256_PUBLIC_KEY,
            algorithms=["RS256"],
            options={"require": ["sub", "org_id", "org_role", "exp"]},
        )
        return {
            "user_id": payload.get("sub", ""),
            "org_id": payload.get("org_id", ""),
            "org_role": payload.get("org_role", ""),
            "org_name": payload.get("org_name", ""),
            "state_code": payload.get("state_code", ""),
            "auth_method": "rs256_jwt",
            "authenticated": True,
        }
    except Exception:
        return None


async def authenticate(
    api_key: Optional[str] = Security(api_key_header),
    credentials: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
) -> Dict[str, Any]:
    """
    Authenticate via API key or org RS256 JWT.

    Priority:
    1. Bearer token as RS256 JWT from chatbot platform (org login) — checked
       first so that nginx's injected X-API-Key does not shadow a real JWT
    2. Bearer token matching ADMIN_API_KEY (plain string)
    3. X-API-Key header matching ADMIN_API_KEY
    """
    admin_key = settings.ADMIN_API_KEY

    if credentials:
        token = credentials.credentials
        # RS256 org JWT wins over everything — nginx injects X-API-Key on every
        # /api/v2/* request, so we must check the Bearer token first or the
        # injected key always short-circuits org routing.
        org_auth = _try_rs256_jwt(token)
        if org_auth:
            return org_auth
        # Fall back: bearer token used as a plain API key
        if admin_key and token == admin_key:
            return {
                "user_id": "admin",
                "auth_method": "bearer",
                "authenticated": True,
            }

    # X-API-Key header (nginx-injected or sent directly by server-side clients)
    if api_key and admin_key and api_key == admin_key:
        return {
            "user_id": "admin",
            "auth_method": "api_key",
            "authenticated": True,
        }

    if not admin_key:
        raise HTTPException(
            status_code=401,
            detail="API key not configured",
        )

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
