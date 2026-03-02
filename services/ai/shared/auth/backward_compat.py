"""
Backward Compatibility Layer

Maps legacy API keys to JWT claims for migration period.
Supports:
- Admin Chat API keys (X-API-Key header)
- Chatbot Platform API keys (X-API-Key header with DB lookup)
- Claims Automation bearer tokens (simpler JWT with HS256)
"""

import hashlib
import logging
from typing import Optional, Dict, Any, List
from datetime import datetime

from .models import User, Roles
from .jwt_provider import jwt_provider

logger = logging.getLogger(__name__)


class BackwardCompatAuth:
    """
    Backward compatibility authentication handler.
    
    During the migration period (30-60 days), this layer:
    1. Accepts legacy API key authentication
    2. Validates the key
    3. Maps to equivalent JWT claims
    4. Returns a User object matching JWT authentication
    
    This allows gradual migration of clients without breaking existing integrations.
    """
    
    # Migration phases
    PHASE_GRACE = "grace"           # Days 0-30: Accept both, no warnings
    PHASE_WARNING = "warning"       # Days 31-60: Accept both, log warnings
    PHASE_DEPRECATION = "deprecation"  # Days 61-90: Accept both, return deprecation headers
    PHASE_SUNSET = "sunset"         # Day 91+: Reject old keys
    
    def __init__(
        self,
        admin_api_key: Optional[str] = None,
        platform_admin_key: Optional[str] = None,
        migration_phase: str = "grace"
    ):
        """
        Initialize backward compatibility layer.
        
        Args:
            admin_api_key: Legacy admin API key for Admin Chat
            platform_admin_key: Legacy platform admin key for Chatbot Platform
            migration_phase: Current migration phase
        """
        self.admin_api_key = admin_api_key
        self.platform_admin_key = platform_admin_key
        self.migration_phase = migration_phase
        
        # Key mappings - defines what JWT claims each legacy key maps to
        self._key_mappings: Dict[str, Dict[str, Any]] = {}
        
        # Migration tracking
        self._migration_start: Optional[datetime] = None
        
        logger.info(f"BackwardCompatAuth initialized (phase={migration_phase})")
    
    def configure_key_mapping(
        self,
        api_key_hash: str,
        user_id: str,
        roles: List[str],
        state_code: Optional[str] = None,
        organization_id: Optional[str] = None
    ):
        """
        Configure a mapping from API key to JWT claims.
        
        This allows database-backed API keys to be mapped to their
        equivalent JWT claims without DB lookup on every request.
        
        Args:
            api_key_hash: SHA256 hash of the API key
            user_id: User identifier to use in JWT
            roles: Roles to assign
            state_code: State/tenant code
            organization_id: Organization identifier
        """
        self._key_mappings[api_key_hash] = {
            "user_id": user_id,
            "roles": roles,
            "state_code": state_code,
            "organization_id": organization_id,
            "auth_method": "api_key_legacy"
        }
        logger.debug(f"Configured key mapping for user={user_id}")
    
    def validate_admin_api_key(self, api_key: str) -> Optional[User]:
        """
        Validate legacy Admin Chat API key.
        
        Args:
            api_key: The API key from X-API-Key header
            
        Returns:
            User object if valid, None otherwise
        """
        if not api_key or not self.admin_api_key:
            return None
        
        # Simple string comparison for admin key
        if api_key == self.admin_api_key:
            self._log_migration_warning("admin_api_key")
            return User(
                user_id="admin",
                username="admin",
                roles=[Roles.ADMIN_SQL, Roles.ADMIN_CONFIG, Roles.PLATFORM_ADMIN],
                auth_method="api_key_legacy",
                state_code=None
            )
        
        return None
    
    def validate_platform_api_key(self, api_key: str) -> Optional[User]:
        """
        Validate legacy Chatbot Platform API key.
        
        In production, this would hash the key and look up in database.
        For the migration layer, we use pre-configured mappings.
        
        Args:
            api_key: The API key from X-API-Key header
            
        Returns:
            User object if valid, None otherwise
        """
        if not api_key:
            return None
        
        # Calculate hash
        key_hash = hashlib.sha256(api_key.encode()).hexdigest()
        
        # Check for platform admin key (unhashed for simplicity)
        if self.platform_admin_key and api_key == self.platform_admin_key:
            self._log_migration_warning("platform_admin_key")
            return User(
                user_id="platform_admin",
                username="platform_admin",
                roles=[Roles.PLATFORM_ADMIN, Roles.CHATBOT_ADMIN],
                auth_method="api_key_legacy",
                state_code=None
            )
        
        # Check configured mappings
        if key_hash in self._key_mappings:
            mapping = self._key_mappings[key_hash]
            self._log_migration_warning("mapped_api_key")
            return User(
                user_id=mapping["user_id"],
                roles=mapping["roles"],
                state_code=mapping.get("state_code"),
                organization_id=mapping.get("organization_id"),
                auth_method=mapping["auth_method"]
            )
        
        return None
    
    def validate_legacy_jwt(self, token: str) -> Optional[User]:
        """
        Validate legacy HS256 JWT tokens from Claims Automation.
        
        These tokens use a shared secret instead of RS256.
        
        Args:
            token: JWT string (likely with alg=HS256)
            
        Returns:
            User object if valid, None otherwise
        """
        try:
            import jwt
            import os
            
            # Get legacy secret from environment
            legacy_secret = os.getenv("JWT_SECRET_KEY_LEGACY") or os.getenv("JWT_SECRET_KEY")
            if not legacy_secret:
                return None
            
            # Attempt to decode with HS256
            payload = jwt.decode(
                token,
                legacy_secret,
                algorithms=["HS256"],
                options={"verify_exp": True}
            )
            
            self._log_migration_warning("legacy_jwt_hs256")
            
            return User(
                user_id=payload.get("user_id", "unknown"),
                username=payload.get("username"),
                email=payload.get("email"),
                roles=payload.get("roles", []),
                auth_method="jwt_legacy_hs256"
            )
            
        except Exception as e:
            # Not a valid legacy JWT
            logger.debug(f"Legacy JWT validation failed: {e}")
            return None
    
    def try_authenticate(
        self,
        api_key: Optional[str] = None,
        bearer_token: Optional[str] = None
    ) -> Optional[User]:
        """
        Try to authenticate using legacy methods.
        
        Attempts authentication in order:
        1. API key (Admin Chat style)
        2. API key (Platform style)
        3. Legacy JWT (HS256)
        
        Args:
            api_key: X-API-Key header value
            bearer_token: Authorization header value (without "Bearer ")
            
        Returns:
            User if authenticated, None otherwise
        """
        # Try API key methods first
        if api_key:
            # Try admin key
            user = self.validate_admin_api_key(api_key)
            if user:
                return user
            
            # Try platform key
            user = self.validate_platform_api_key(api_key)
            if user:
                return user
        
        # Try legacy JWT
        if bearer_token:
            user = self.validate_legacy_jwt(bearer_token)
            if user:
                return user
        
        return None
    
    def _log_migration_warning(self, auth_method: str):
        """Log migration warning based on current phase"""
        if self.migration_phase == self.PHASE_WARNING:
            logger.warning(
                f"[MIGRATION] Legacy auth method '{auth_method}' used. "
                "Please migrate to RS256 JWT authentication."
            )
        elif self.migration_phase == self.PHASE_DEPRECATION:
            logger.warning(
                f"[DEPRECATION] Legacy auth method '{auth_method}' used. "
                "This will be REMOVED SOON. Migrate to RS256 JWT immediately."
            )
    
    def get_migration_headers(self) -> Dict[str, str]:
        """
        Get HTTP headers to include in responses during migration.
        
        Returns:
            Dict of header names to values
        """
        headers = {}
        
        if self.migration_phase == self.PHASE_WARNING:
            headers["X-Auth-Migration"] = "warn"
            headers["X-Auth-Deprecation-Date"] = "2024-04-01"
        
        elif self.migration_phase == self.PHASE_DEPRECATION:
            headers["X-Auth-Migration"] = "deprecate"
            headers["X-Auth-Deprecation-Date"] = "2024-04-01"
            headers["X-Auth-Alternative"] = "RS256 JWT"
        
        elif self.migration_phase == self.PHASE_SUNSET:
            headers["X-Auth-Migration"] = "sunset"
            headers["X-Auth-Error"] = "Legacy authentication no longer supported"
        
        return headers
    
    def is_legacy_request(self, user: User) -> bool:
        """
        Check if a User was authenticated via legacy method.
        
        Args:
            user: User object from authentication
            
        Returns:
            True if user was authenticated via legacy method
        """
        return user.auth_method in ["api_key_legacy", "jwt_legacy_hs256"]
    
    def generate_jwt_from_legacy(self, user: User) -> Optional[str]:
        """
        Generate a new RS256 JWT for a user authenticated via legacy method.
        
        This enables gradual migration - client authenticates with old key,
        receives new JWT in response, can use JWT for subsequent requests.
        
        Args:
            user: User authenticated via legacy method
            
        Returns:
            New RS256 JWT string
        """
        try:
            return jwt_provider.create_access_token(
                user_id=user.user_id,
                roles=user.roles,
                state_code=user.state_code,
                organization_id=user.organization_id,
                username=user.username,
                email=user.email,
                full_name=user.full_name
            )
        except Exception as e:
            logger.error(f"Failed to generate JWT from legacy auth: {e}")
            return None


# Global instance
backward_compat = BackwardCompatAuth()


def configure_backward_compat(
    admin_api_key: Optional[str] = None,
    platform_admin_key: Optional[str] = None,
    migration_phase: str = "grace"
) -> BackwardCompatAuth:
    """
    Configure the global backward compatibility layer.
    
    Args:
        admin_api_key: Legacy admin API key
        platform_admin_key: Legacy platform admin key
        migration_phase: Migration phase name
        
    Returns:
        Configured BackwardCompatAuth instance
    """
    global backward_compat
    backward_compat = BackwardCompatAuth(
        admin_api_key=admin_api_key,
        platform_admin_key=platform_admin_key,
        migration_phase=migration_phase
    )
    return backward_compat
