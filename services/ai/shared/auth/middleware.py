"""
FastAPI Middleware and Dependencies

Authentication middleware and dependency functions for FastAPI applications.
Provides seamless integration with the unified auth system.
"""

import logging
from typing import Optional, Callable
from datetime import datetime

from fastapi import Request, HTTPException, status, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from .models import User, TokenData, AuthContext
from .jwt_provider import jwt_provider
from .backward_compat import backward_compat
from .roles import RoleHierarchy

logger = logging.getLogger(__name__)

# Security schemes
bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Authentication middleware for FastAPI applications.
    
    This middleware:
    1. Extracts JWT or API key from request headers
    2. Validates the authentication
    3. Attaches user context to request.state
    4. Handles authentication errors gracefully
    
    Usage:
        app.add_middleware(AuthMiddleware, exempt_paths=["/health", "/docs"])
    """
    
    def __init__(
        self,
        app: ASGIApp,
        exempt_paths: Optional[list] = None,
        require_auth: bool = False,
        forward_auth_header: str = "X-Authenticated-User"
    ):
        """
        Initialize auth middleware.
        
        Args:
            app: FastAPI application
            exempt_paths: List of paths that don't require authentication
            require_auth: Whether to reject unauthenticated requests
            forward_auth_header: Header to forward to downstream services
        """
        super().__init__(app)
        self.exempt_paths = set(exempt_paths or ["/health", "/healthz", "/docs", "/openapi.json", "/api/docs"])
        self.require_auth = require_auth
        self.forward_auth_header = forward_auth_header
    
    async def dispatch(self, request: Request, call_next):
        """Process request with authentication"""
        
        # Check if path is exempt
        path = request.url.path
        if any(path.startswith(exempt) for exempt in self.exempt_paths):
            return await call_next(request)
        
        # Attempt authentication
        user = await self._authenticate_request(request)
        
        if user:
            # Attach user to request state
            request.state.user = user
            request.state.authenticated = True
            request.state.auth_context = AuthContext(
                user=user,
                auth_method=user.auth_method
            )
        else:
            request.state.user = None
            request.state.authenticated = False
            
            if self.require_auth:
                return self._unauthorized_response("Authentication required")
        
        # Continue to next middleware/handler
        response = await call_next(request)
        
        # Add migration headers if applicable
        if user and backward_compat.is_legacy_request(user):
            headers = backward_compat.get_migration_headers()
            for header, value in headers.items():
                response.headers[header] = value
        
        return response
    
    async def _authenticate_request(self, request: Request) -> Optional[User]:
        """Attempt to authenticate the request"""
        
        # Try JWT Bearer token first
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.replace("Bearer ", "")
            user = await self._authenticate_jwt(token)
            if user:
                return user
        
        # Try API key
        api_key = request.headers.get("X-API-Key")
        if api_key:
            # Try backward compatibility
            user = backward_compat.try_authenticate(api_key=api_key)
            if user:
                return user
        
        return None
    
    async def _authenticate_jwt(self, token: str) -> Optional[User]:
        """Authenticate using JWT"""
        try:
            token_data = jwt_provider.decode_token(token)
            return token_data.to_user(auth_method="jwt")
        except Exception as e:
            logger.debug(f"JWT authentication failed: {e}")
            return None
    
    def _unauthorized_response(self, detail: str):
        """Create unauthorized response"""
        from starlette.responses import JSONResponse
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": detail},
            headers={"WWW-Authenticate": "Bearer"}
        )


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    api_key: Optional[str] = Depends(api_key_scheme)
) -> User:
    """
    FastAPI dependency to get the current authenticated user.
    
    Tries authentication methods in order:
    1. JWT Bearer token
    2. API key (with backward compatibility)
    
    Args:
        credentials: Bearer token from Authorization header
        api_key: API key from X-API-Key header
        
    Returns:
        Authenticated User object
        
    Raises:
        HTTPException: 401 if authentication fails
    """
    # Try JWT first
    if credentials:
        try:
            token_data = jwt_provider.decode_token(credentials.credentials)
            return token_data.to_user(auth_method="jwt")
        except Exception as e:
            # Try legacy JWT
            user = backward_compat.validate_legacy_jwt(credentials.credentials)
            if user:
                return user
            logger.debug(f"Bearer token validation failed: {e}")
    
    # Try API key
    if api_key:
        # Backward compatibility
        user = backward_compat.try_authenticate(api_key=api_key)
        if user:
            return user
    
    # Authentication failed
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing authentication credentials",
        headers={"WWW-Authenticate": "Bearer"}
    )


async def optional_auth(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    api_key: Optional[str] = Depends(api_key_scheme)
) -> Optional[User]:
    """
    FastAPI dependency for optional authentication.
    
    Returns user if authenticated, None otherwise.
    Does not raise exception for unauthenticated requests.
    
    Usage:
        @app.get("/public-data")
        async def get_data(user: Optional[User] = Depends(optional_auth)):
            if user:
                return personalized_data(user)
            return public_data()
    """
    try:
        return await get_current_user(credentials, api_key)
    except HTTPException:
        return None


async def get_auth_context(
    user: User = Depends(get_current_user)
) -> AuthContext:
    """
    Get full authentication context including token data.
    
    Usage:
        @app.get("/audit-data")
        async def audit(context: AuthContext = Depends(get_auth_context)):
            log_access(context)
            ...
    """
    return AuthContext(
        user=user,
        auth_method=user.auth_method
    )


def require_role(required_role: str) -> Callable:
    """
    FastAPI dependency factory to require a specific role.
    
    Usage:
        @app.get("/clinical-data")
        async def get_data(user: User = Depends(require_role("clinical:read"))):
            ...
    """
    async def checker(user: User = Depends(get_current_user)) -> User:
        effective_roles = RoleHierarchy.get_effective_roles(user.roles)
        
        if required_role not in effective_roles:
            logger.warning(
                f"Access denied: user={user.user_id} missing role={required_role}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Required role: {required_role}"
            )
        
        return user
    
    return checker


def require_any_role(required_roles: list) -> Callable:
    """
    FastAPI dependency factory to require any of the specified roles.
    
    Usage:
        @app.get("/admin-data")
        async def get_data(user: User = Depends(require_any_role(["admin:sql", "admin:config"]))):
            ...
    """
    async def checker(user: User = Depends(get_current_user)) -> User:
        effective_roles = RoleHierarchy.get_effective_roles(user.roles)
        
        if not any(role in effective_roles for role in required_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Required any of: {', '.join(required_roles)}"
            )
        
        return user
    
    return checker


def require_all_roles(required_roles: list) -> Callable:
    """
    FastAPI dependency factory to require all specified roles.
    
    Usage:
        @app.post("/sensitive-operation")
        async def operation(user: User = Depends(require_all_roles(["claims:admin", "admin:audit"]))):
            ...
    """
    async def checker(user: User = Depends(get_current_user)) -> User:
        effective_roles = RoleHierarchy.get_effective_roles(user.roles)
        
        missing_roles = set(required_roles) - effective_roles
        if missing_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Missing roles: {', '.join(missing_roles)}"
            )
        
        return user
    
    return checker


def require_state_access(state_param: str = "state_code") -> Callable:
    """
    FastAPI dependency factory to require state-level access.
    
    Platform admins can access any state.
    Other users can only access their assigned state.
    
    Usage:
        @app.get("/states/{state_code}/claims")
        async def get_claims(
            state_code: str,
            user: User = Depends(require_state_access())
        ):
            ...
    """
    async def checker(
        request: Request,
        user: User = Depends(get_current_user)
    ) -> User:
        # Platform admins bypass state checks
        if Roles.PLATFORM_ADMIN in user.roles:
            return user
        
        # Get state from path parameter
        state_code = request.path_params.get(state_param)
        
        if state_code and user.state_code:
            if user.state_code.upper() != state_code.upper():
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Access denied for state: {state_code}"
                )
        
        return user
    
    return checker


def require_same_state_or_admin() -> Callable:
    """
    Require user to be accessing their own state OR be an admin.
    
    This is a common pattern for state-isolated endpoints.
    """
    async def checker(
        request: Request,
        user: User = Depends(get_current_user)
    ) -> User:
        # Admins can access any state
        if Roles.PLATFORM_ADMIN in user.roles:
            return user
        
        # Get state from various sources
        state_code = None
        
        # Try path params
        state_code = request.path_params.get("state_code")
        
        # Try query params
        if not state_code:
            state_code = request.query_params.get("state_code")
        
        # Try body (for POST/PUT) - would need to parse JSON
        # This is simplified - production would need proper body parsing
        
        if state_code and user.state_code:
            if user.state_code.upper() != state_code.upper():
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Access denied for state: {state_code}"
                )
        
        return user
    
    return checker


# Convenience re-exports for backward compatibility
from .roles import (
    require_clinical_read,
    require_clinical_search,
    require_clinical_admin,
    require_claims_read,
    require_claims_process,
    require_claims_admin,
    require_admin_sql,
    require_admin_config,
    require_admin_audit,
    require_chatbot_public,
    require_chatbot_admin,
    require_platform_admin,
    require_any_admin,
    PermissionChecker
)
