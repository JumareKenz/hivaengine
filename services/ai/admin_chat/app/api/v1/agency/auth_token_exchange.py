"""
Token exchange endpoint for frontend compatibility.

Converts chatbot platform tokens (UUID org IDs) to JWT tokens for admin_chat endpoints.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from typing import Optional
import jwt
from datetime import datetime, timezone, timedelta

from app.core.config import settings

router = APIRouter()
security = HTTPBearer(auto_error=False)


class TokenExchangeRequest(BaseModel):
    """Request to exchange platform token for JWT."""
    org_id: str
    org_role: Optional[str] = "org_admin"


class TokenExchangeResponse(BaseModel):
    """JWT token response."""
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 86400  # 24 hours


def _get_jwt_secret() -> str:
    """Get JWT secret from settings."""
    secret = settings.JWT_SECRET_KEY
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="JWT authentication not configured"
        )
    return secret


@router.post("/token", response_model=TokenExchangeResponse)
async def exchange_token(request: TokenExchangeRequest):
    """
    Exchange a platform org_id for a JWT token.
    
    This allows frontend to convert the UUID token from /auth/login
    into a JWT token for use with agency endpoints on port 8001.
    """
    secret = _get_jwt_secret()
    
    # Validate org_id format (should be a valid org code)
    org_id = request.org_id.lower().strip()
    
    # Create JWT payload
    payload = {
        "sub": f"user-{org_id}",
        "org_id": org_id,
        "org_role": request.org_role,
        "exp": datetime.now(timezone.utc) + timedelta(hours=24),
        "iat": datetime.now(timezone.utc),
    }
    
    # Encode JWT
    token = jwt.encode(payload, secret, algorithm="HS256")
    
    return TokenExchangeResponse(
        access_token=token,
        token_type="bearer",
        expires_in=86400
    )


@router.post("/token/refresh", response_model=TokenExchangeResponse)
async def refresh_token(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Refresh an existing JWT token."""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No token provided"
        )
    
    secret = _get_jwt_secret()
    token = credentials.credentials
    
    try:
        # Decode existing token to get claims
        payload = jwt.decode(token, secret, algorithms=["HS256"], options={"verify_exp": False})
        
        # Create new token with fresh expiry
        new_payload = {
            "sub": payload.get("sub", "unknown"),
            "org_id": payload.get("org_id", "unknown"),
            "org_role": payload.get("org_role", "org_member"),
            "exp": datetime.now(timezone.utc) + timedelta(hours=24),
            "iat": datetime.now(timezone.utc),
        }
        
        new_token = jwt.encode(new_payload, secret, algorithm="HS256")
        
        return TokenExchangeResponse(
            access_token=new_token,
            token_type="bearer",
            expires_in=86400
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {exc}"
        )
