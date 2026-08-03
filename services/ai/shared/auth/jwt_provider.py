"""
JWT Provider - Issuance and Validation

Implements RS256 asymmetric JWT signing and verification.
Supports key rotation with dual-key acceptance.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Tuple
import jwt
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError, InvalidKeyError

from .models import JWTPayload, TokenData, User, TokenPair

logger = logging.getLogger(__name__)


class JWTProvider:
    """
    JWT token provider with RS256 asymmetric cryptography.
    
    Features:
    - RS256 signing (private key) and verification (public key)
    - Dual-key support for zero-downtime rotation
    - Clock skew tolerance (60 seconds)
    - Explicit algorithm allowlist (prevents alg confusion attacks)
    """
    
    # Allowed algorithms - ONLY RS256 for security
    ALLOWED_ALGORITHMS = ["RS256"]
    
    # Clock skew tolerance in seconds
    CLOCK_SKEW_SECONDS = 60
    
    # Default token lifetimes
    ACCESS_TOKEN_EXPIRE_MINUTES = 60  # 1 hour
    REFRESH_TOKEN_EXPIRE_HOURS = 24   # 24 hours
    
    def __init__(
        self,
        private_key: Optional[str] = None,
        public_key: Optional[str] = None,
        secondary_public_key: Optional[str] = None,
        issuer: str = "hiva-auth",
        audience: Optional[str] = None
    ):
        """
        Initialize JWT provider.
        
        Args:
            private_key: RSA private key for signing (PEM format)
            public_key: RSA public key for verification (PEM format)
            secondary_public_key: Secondary public key for rotation window
            issuer: Token issuer claim
            audience: Expected audience claim
        """
        self.private_key = private_key
        self.public_key = public_key
        self.secondary_public_key = secondary_public_key
        self.issuer = issuer
        self.audience = audience
        
        # Validate key configuration
        if self.private_key and not self.public_key:
            raise ValueError("public_key required when private_key is provided")
        
        logger.info(f"JWTProvider initialized (issuer={issuer}, alg=RS256)")
    
    def create_access_token(
        self,
        user_id: str,
        roles: List[str],
        state_code: Optional[str] = None,
        organization_id: Optional[str] = None,
        username: Optional[str] = None,
        email: Optional[str] = None,
        full_name: Optional[str] = None,
        extra_claims: Optional[Dict[str, Any]] = None,
        expires_delta: Optional[timedelta] = None
    ) -> str:
        """
        Create a new JWT access token.
        
        Args:
            user_id: Unique user identifier (sub claim)
            roles: List of role strings
            state_code: Optional state/tenant code
            organization_id: Optional organization ID
            username: Optional username
            email: Optional email
            full_name: Optional full name
            extra_claims: Additional custom claims
            expires_delta: Custom expiration time
            
        Returns:
            Signed JWT string
            
        Raises:
            ValueError: If private key is not configured
        """
        if not self.private_key:
            raise ValueError("Private key not configured - cannot issue tokens")
        
        now = datetime.now(timezone.utc)
        expires = now + (expires_delta or timedelta(minutes=self.ACCESS_TOKEN_EXPIRE_MINUTES))
        
        # Build payload
        payload = {
            # Standard claims
            "sub": user_id,
            "iss": self.issuer,
            "iat": int(now.timestamp()),
            "exp": int(expires.timestamp()),
            "jti": str(uuid.uuid4()),
            
            # Custom claims
            "roles": roles,
            "type": "access"
        }
        
        # Add optional claims
        if self.audience:
            payload["aud"] = self.audience
        if state_code:
            payload["state_code"] = state_code.upper()
        if organization_id:
            payload["org_id"] = organization_id
        if username:
            payload["username"] = username
        if email:
            payload["email"] = email
        if full_name:
            payload["full_name"] = full_name
        
        # Add extra claims
        if extra_claims:
            # Prevent overriding standard claims
            for key, value in extra_claims.items():
                if key not in payload:
                    payload[key] = value
        
        try:
            token = jwt.encode(
                payload,
                self.private_key,
                algorithm="RS256"
            )
            logger.debug(f"Created access token for user={user_id}, roles={roles}")
            return token
            
        except Exception as e:
            logger.error(f"Failed to create token: {e}")
            raise
    
    def create_refresh_token(
        self,
        user_id: str,
        token_id: Optional[str] = None
    ) -> str:
        """
        Create a refresh token.
        
        Refresh tokens are long-lived but contain minimal claims.
        They can only be used to obtain new access tokens.
        
        Args:
            user_id: User identifier
            token_id: Optional token ID for tracking
            
        Returns:
            Signed refresh token
        """
        if not self.private_key:
            raise ValueError("Private key not configured - cannot issue tokens")
        
        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=self.REFRESH_TOKEN_EXPIRE_HOURS)
        
        payload = {
            "sub": user_id,
            "iss": self.issuer,
            "iat": int(now.timestamp()),
            "exp": int(expires.timestamp()),
            "jti": token_id or str(uuid.uuid4()),
            "type": "refresh"
        }
        
        return jwt.encode(payload, self.private_key, algorithm="RS256")
    
    def create_token_pair(
        self,
        user_id: str,
        roles: List[str],
        state_code: Optional[str] = None,
        organization_id: Optional[str] = None,
        username: Optional[str] = None,
        email: Optional[str] = None,
        full_name: Optional[str] = None,
        extra_claims: Optional[Dict[str, Any]] = None
    ) -> TokenPair:
        """
        Create both access and refresh tokens.
        
        Returns:
            TokenPair with access_token and refresh_token
        """
        access_token = self.create_access_token(
            user_id=user_id,
            roles=roles,
            state_code=state_code,
            organization_id=organization_id,
            username=username,
            email=email,
            full_name=full_name,
            extra_claims=extra_claims
        )
        
        refresh_token = self.create_refresh_token(user_id)
        
        return TokenPair(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type="bearer",
            expires_in=self.ACCESS_TOKEN_EXPIRE_MINUTES * 60
        )
    
    def decode_token(
        self,
        token: str,
        verify_exp: bool = True,
        allowed_types: Optional[List[str]] = None
    ) -> TokenData:
        """
        Decode and validate a JWT token.
        
        Args:
            token: JWT string to decode
            verify_exp: Whether to verify expiration
            allowed_types: List of allowed token types (e.g., ["access"])
            
        Returns:
            TokenData with extracted claims
            
        Raises:
            ExpiredSignatureError: If token is expired
            InvalidTokenError: If token is invalid
        """
        if not self.public_key:
            raise ValueError("Public key not configured - cannot verify tokens")
        
        # Try primary public key
        try:
            return self._decode_with_key(token, self.public_key, verify_exp, allowed_types)
        except InvalidTokenError as e:
            # Try secondary key if available (rotation window)
            if self.secondary_public_key:
                try:
                    return self._decode_with_key(
                        token, self.secondary_public_key, verify_exp, allowed_types
                    )
                except InvalidTokenError:
                    pass  # Fall through to raise original error
            raise
    
    def _decode_with_key(
        self,
        token: str,
        public_key: str,
        verify_exp: bool,
        allowed_types: Optional[List[str]]
    ) -> TokenData:
        """Internal: decode with specific key"""
        
        options = {}
        if not verify_exp:
            options["verify_exp"] = False
        
        payload = jwt.decode(
            token,
            public_key,
            algorithms=self.ALLOWED_ALGORITHMS,
            options=options,
            audience=self.audience,
            issuer=self.issuer,
            leeway=self.CLOCK_SKEW_SECONDS
        )
        
        # Validate token type if specified
        if allowed_types:
            token_type = payload.get("type", "access")
            if token_type not in allowed_types:
                raise InvalidTokenError(f"Invalid token type: {token_type}")
        
        return self._payload_to_token_data(payload)
    
    def _payload_to_token_data(self, payload: Dict[str, Any]) -> TokenData:
        """Convert JWT payload dict to TokenData"""
        
        # Parse timestamps
        iat = payload.get("iat")
        exp = payload.get("exp")
        
        issued_at = datetime.fromtimestamp(iat, tz=timezone.utc) if iat else None
        expires_at = datetime.fromtimestamp(exp, tz=timezone.utc) if exp else None
        
        return TokenData(
            user_id=payload.get("sub", ""),
            username=payload.get("username"),
            email=payload.get("email"),
            full_name=payload.get("full_name"),
            roles=payload.get("roles", []),
            state_code=payload.get("state_code"),
            organization_id=payload.get("org_id"),
            organization_name=payload.get("org_name"),
            org_role=payload.get("org_role"),
            issued_at=issued_at,
            expires_at=expires_at,
            token_id=payload.get("jti")
        )
    
    def verify_token(
        self,
        token: str,
        required_roles: Optional[List[str]] = None,
        required_state: Optional[str] = None
    ) -> TokenData:
        """
        Verify a token and optionally check roles/state.
        
        Args:
            token: JWT string
            required_roles: List of roles that must be present
            required_state: State code that must match
            
        Returns:
            TokenData if valid
            
        Raises:
            ExpiredSignatureError: If token expired
            InvalidTokenError: If token invalid or missing required claims
        """
        token_data = self.decode_token(token, allowed_types=["access"])
        
        # Check required roles
        if required_roles:
            user_roles = set(token_data.roles)
            missing_roles = set(required_roles) - user_roles
            if missing_roles:
                raise InvalidTokenError(
                    f"Missing required roles: {missing_roles}"
                )
        
        # Check state requirement
        if required_state and token_data.state_code:
            if token_data.state_code.upper() != required_state.upper():
                raise InvalidTokenError(
                    f"State mismatch: expected {required_state}, got {token_data.state_code}"
                )
        
        return token_data
    
    def refresh_access_token(self, refresh_token: str) -> str:
        """
        Create new access token from refresh token.
        
        Args:
            refresh_token: Valid refresh token
            
        Returns:
            New access token
        """
        # Decode and validate refresh token
        token_data = self._decode_with_key(
            refresh_token, self.public_key, verify_exp=True, allowed_types=["refresh"]
        )
        
        # Create new access token with same user info
        # Note: We need to store refresh token metadata to get full user info
        # For now, create minimal access token
        return self.create_access_token(
            user_id=token_data.user_id,
            roles=[],  # Would need to fetch from database
            state_code=token_data.state_code
        )
    
    def get_token_info(self, token: str) -> Dict[str, Any]:
        """
        Get token information without full validation.
        
        Useful for debugging and logging.
        Does NOT verify signature or expiration.
        
        Returns:
            Dict with token header and payload (if decodeable)
        """
        try:
            # Decode without verification
            header = jwt.get_unverified_header(token)
            payload = jwt.decode(token, options={"verify_signature": False})
            
            return {
                "header": header,
                "payload": payload,
                "valid_format": True
            }
        except Exception as e:
            return {
                "error": str(e),
                "valid_format": False
            }
    
    @staticmethod
    def generate_key_pair(key_size: int = 2048) -> Tuple[str, str]:
        """
        Generate a new RSA key pair.
        
        Args:
            key_size: RSA key size (default 2048)
            
        Returns:
            Tuple of (private_key_pem, public_key_pem)
        """
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.hazmat.backends import default_backend
            
            private_key = rsa.generate_private_key(
                public_exponent=65537,
                key_size=key_size,
                backend=default_backend()
            )
            
            private_pem = private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption()
            ).decode()
            
            public_pem = private_key.public_key().public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo
            ).decode()
            
            return private_pem, public_pem
            
        except ImportError:
            raise ImportError(
                "cryptography package required for key generation. "
                "Install with: pip install cryptography"
            )


# Global instance - configured at startup
jwt_provider = JWTProvider()


def configure_jwt_provider(
    private_key: Optional[str] = None,
    public_key: Optional[str] = None,
    secondary_public_key: Optional[str] = None,
    issuer: str = "hiva-auth",
    audience: Optional[str] = None
) -> JWTProvider:
    """
    Configure the global JWT provider instance.
    
    Call this during application startup.
    
    Returns:
        Configured JWTProvider instance
    """
    global jwt_provider
    jwt_provider = JWTProvider(
        private_key=private_key,
        public_key=public_key,
        secondary_public_key=secondary_public_key,
        issuer=issuer,
        audience=audience
    )
    return jwt_provider
