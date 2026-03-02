"""
HIVA Unified Authentication Module

Provides JWT-based authentication with RS256 asymmetric keys,
role-based access control, and backward compatibility for legacy API keys.

Usage:
    from shared.auth import require_role, get_current_user, User
    
    @app.get("/protected")
    async def protected_endpoint(user: User = Depends(require_role("clinical:read"))):
        return {"message": f"Hello {user.user_id}"}
"""

from .models import User, TokenData, RoleHierarchy
from .jwt_provider import JWTProvider, jwt_provider
from .key_manager import KeyManager, key_manager
from .middleware import AuthMiddleware, require_role, get_current_user, optional_auth
from .backward_compat import BackwardCompatAuth, backward_compat
from .roles import Roles, require_any_role, require_all_roles

__all__ = [
    # Models
    "User",
    "TokenData", 
    "RoleHierarchy",
    
    # Core providers
    "JWTProvider",
    "jwt_provider",
    "KeyManager",
    "key_manager",
    
    # Middleware & dependencies
    "AuthMiddleware",
    "require_role",
    "get_current_user",
    "optional_auth",
    
    # Backward compatibility
    "BackwardCompatAuth",
    "backward_compat",
    
    # Role utilities
    "Roles",
    "require_any_role",
    "require_all_roles",
]

__version__ = "1.0.0"
