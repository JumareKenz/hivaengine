"""
JWT Authentication for Voice Service WebSocket connections.

Validates RS256 tokens issued by the chatbot_platform service.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import jwt
from fastapi import HTTPException, Query, WebSocketException, status
from pydantic import BaseModel

from app.core.config import get_settings

logger = logging.getLogger("hiva.voice.security")


class VoiceUser(BaseModel):
    """Authenticated user for voice sessions."""
    user_id: str
    org_id: Optional[str] = None
    email: Optional[str] = None
    permissions: list = []
    
    @property
    def session_key(self) -> str:
        """Generate Redis session key for this user."""
        return f"voice:session:{self.user_id}:{self.org_id or 'noorg'}"


class JWTValidator:
    """RS256 JWT validator with public key caching."""
    
    def __init__(self):
        self._public_key: Optional[str] = None
        self._key_loaded_at: Optional[datetime] = None
        
    def _load_public_key(self) -> str:
        """Load RSA public key from file."""
        settings = get_settings()
        key_path = Path(settings.JWT_PUBLIC_KEY_PATH)
        
        if not key_path.exists():
            raise RuntimeError(f"JWT public key not found: {key_path}")
            
        key_content = key_path.read_text()
        self._public_key = key_content
        self._key_loaded_at = datetime.now(timezone.utc)
        logger.debug(f"Loaded JWT public key from {key_path}")
        return key_content
    
    def get_public_key(self) -> str:
        """Get cached or fresh public key."""
        # Reload if never loaded or if it's been a while (24 hours)
        if (
            self._public_key is None 
            or self._key_loaded_at is None
            or (datetime.now(timezone.utc) - self._key_loaded_at).days >= 1
        ):
            return self._load_public_key()
        return self._public_key
    
    def validate_token(self, token: str) -> VoiceUser:
        """
        Validate JWT and return VoiceUser.
        
        Raises:
            WebSocketException: For WebSocket context (1008 = policy violation)
            HTTPException: For HTTP context
        """
        settings = get_settings()
        
        try:
            public_key = self.get_public_key()
            
            payload = jwt.decode(
                token,
                public_key,
                algorithms=[settings.JWT_ALGORITHM],
                issuer=settings.JWT_ISSUER,
                options={
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_iss": True,
                }
            )
            
            user = VoiceUser(
                user_id=payload.get("sub") or payload.get("user_id"),
                org_id=payload.get("org_id"),
                email=payload.get("email"),
                permissions=payload.get("permissions", []),
            )
            
            if not user.user_id:
                raise ValueError("Token missing user identifier (sub/user_id)")
                
            logger.debug(f"Authenticated user: {user.user_id}, org: {user.org_id}")
            return user
            
        except jwt.ExpiredSignatureError:
            logger.warning("JWT validation failed: token expired")
            raise WebSocketException(
                code=1008,
                reason="Token expired"
            )
        except jwt.InvalidTokenError as e:
            logger.warning(f"JWT validation failed: {e}")
            raise WebSocketException(
                code=1008,
                reason="Invalid token"
            )
        except Exception as e:
            logger.error(f"JWT validation error: {e}")
            raise WebSocketException(
                code=1011,  # Server error
                reason="Authentication failed"
            )


# Global validator instance
_jwt_validator: Optional[JWTValidator] = None


def get_jwt_validator() -> JWTValidator:
    """Get or create JWT validator singleton."""
    global _jwt_validator
    if _jwt_validator is None:
        _jwt_validator = JWTValidator()
    return _jwt_validator


async def validate_websocket_token(token: str = Query(...)) -> VoiceUser:
    """
    FastAPI dependency for WebSocket token validation.
    
    Usage:
        @app.websocket("/voice/stream")
        async def voice_stream(websocket: WebSocket, user: VoiceUser = Depends(validate_websocket_token)):
            ...
    """
    validator = get_jwt_validator()
    return validator.validate_token(token)
