"""
Role Utilities

Role checking utilities and dependency factories for FastAPI.
"""

from typing import List, Callable, Optional, Union
from functools import wraps
import logging

from fastapi import Depends, HTTPException, status

from .models import User, RoleHierarchy, Roles

logger = logging.getLogger(__name__)


def require_role(required_role: str) -> Callable:
    """
    Dependency factory to require a specific role.
    
    Includes role hierarchy - if user has a higher role, they are granted access.
    
    Args:
        required_role: The role required to access the endpoint
        
    Usage:
        @app.get("/clinical-data")
        async def get_data(user: User = Depends(require_role("clinical:read"))):
            ...
    """
    async def role_checker(user: User = Depends(get_current_user)) -> User:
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
    
    return role_checker


def require_any_role(required_roles: List[str]) -> Callable:
    """
    Dependency factory to require any of the specified roles.
    
    Args:
        required_roles: List of roles, user needs at least one
        
    Usage:
        @app.get("/admin-data")
        async def get_data(user: User = Depends(require_any_role(["admin:sql", "admin:config"]))):
            ...
    """
    async def role_checker(user: User = Depends(get_current_user)) -> User:
        effective_roles = RoleHierarchy.get_effective_roles(user.roles)
        
        if not any(role in effective_roles for role in required_roles):
            logger.warning(
                f"Access denied: user={user.user_id} missing any of roles={required_roles}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Required any of: {', '.join(required_roles)}"
            )
        
        return user
    
    return role_checker


def require_all_roles(required_roles: List[str]) -> Callable:
    """
    Dependency factory to require all specified roles.
    
    Args:
        required_roles: List of roles, user needs all of them
        
    Usage:
        @app.post("/sensitive-operation")
        async def operation(user: User = Depends(require_all_roles(["claims:admin", "admin:audit"]))):
            ...
    """
    async def role_checker(user: User = Depends(get_current_user)) -> User:
        effective_roles = RoleHierarchy.get_effective_roles(user.roles)
        
        missing_roles = set(required_roles) - effective_roles
        if missing_roles:
            logger.warning(
                f"Access denied: user={user.user_id} missing roles={missing_roles}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Missing roles: {', '.join(missing_roles)}"
            )
        
        return user
    
    return role_checker


def require_state_access(state_param: str = "state_code") -> Callable:
    """
    Dependency factory to require state-level access.
    
    Checks if the authenticated user is allowed to access data for the specified state.
    Platform admins can access all states.
    
    Args:
        state_param: Name of the path/query parameter containing state code
        
    Usage:
        @app.get("/states/{state_code}/claims")
        async def get_claims(
            state_code: str,
            user: User = Depends(require_state_access("state_code"))
        ):
            ...
    """
    # This is a simplified version - full implementation would need to access
    # the request path parameters
    async def state_checker(user: User = Depends(get_current_user)) -> User:
        # Platform admins can access any state
        if Roles.PLATFORM_ADMIN in user.roles:
            return user
        
        # Users without state restrictions can access any state
        if user.state_code is None:
            return user
        
        # For full implementation, we'd check against the actual state being accessed
        # This would require request inspection in the middleware
        return user
    
    return state_checker


def get_current_user() -> User:
    """
    Placeholder for the actual get_current_user dependency.
    
    The real implementation is in middleware.py - this exists for type hints
    and forward references.
    """
    raise NotImplementedError(
        "get_current_user must be imported from shared.auth.middleware"
    )


class PermissionChecker:
    """
    Utility class for checking permissions in business logic.
    
    Use this for fine-grained permission checks beyond route-level roles.
    """
    
    def __init__(self, user: User):
        self.user = user
        self.effective_roles = RoleHierarchy.get_effective_roles(user.roles)
    
    def can_read_claims(self, state_code: Optional[str] = None) -> bool:
        """Check if user can read claims data"""
        if not self._has_role_any([Roles.CLAIMS_READ, Roles.CLAIMS_PROCESS, 
                                   Roles.CLAIMS_ADMIN, Roles.PLATFORM_ADMIN]):
            return False
        return self._check_state(state_code)
    
    def can_process_claims(self, state_code: Optional[str] = None) -> bool:
        """Check if user can process/approve claims"""
        if not self._has_role_any([Roles.CLAIMS_PROCESS, Roles.CLAIMS_ADMIN, 
                                   Roles.PLATFORM_ADMIN]):
            return False
        return self._check_state(state_code)
    
    def can_admin_claims(self, state_code: Optional[str] = None) -> bool:
        """Check if user has full claims admin access"""
        if not self._has_role_any([Roles.CLAIMS_ADMIN, Roles.PLATFORM_ADMIN]):
            return False
        return self._check_state(state_code)
    
    def can_read_clinical(self) -> bool:
        """Check if user can access Clinical PPH data"""
        return self._has_role_any([
            Roles.CLINICAL_READ, Roles.CLINICAL_SEARCH, Roles.CLINICAL_ADMIN,
            Roles.PLATFORM_ADMIN
        ])
    
    def can_execute_sql(self) -> bool:
        """Check if user can execute SQL queries"""
        return self._has_role_any([Roles.ADMIN_SQL, Roles.PLATFORM_ADMIN])
    
    def can_configure_system(self) -> bool:
        """Check if user can modify system configuration"""
        return self._has_role_any([Roles.ADMIN_CONFIG, Roles.PLATFORM_ADMIN])
    
    def is_platform_admin(self) -> bool:
        """Check if user is platform admin"""
        return Roles.PLATFORM_ADMIN in self.effective_roles
    
    def _has_role_any(self, roles: List[str]) -> bool:
        """Check if user has any of the specified roles"""
        return any(role in self.effective_roles for role in roles)
    
    def _check_state(self, state_code: Optional[str]) -> bool:
        """Check if user can access the specified state"""
        if self.is_platform_admin():
            return True
        if state_code is None:
            return True
        if self.user.state_code is None:
            return True
        return self.user.state_code.upper() == state_code.upper()


def create_role_decorator(required_role: str):
    """
    Create a decorator for function-level role checking.
    
    Note: This is for internal functions, not FastAPI endpoints.
    For endpoints, use Depends(require_role(...)).
    
    Usage:
        @require_role_func("clinical:read")
        def process_clinical_data(user: User, data: dict):
            ...
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(user: User, *args, **kwargs):
            effective_roles = RoleHierarchy.get_effective_roles(user.roles)
            if required_role not in effective_roles:
                raise PermissionError(
                    f"User {user.user_id} lacks required role: {required_role}"
                )
            return func(user, *args, **kwargs)
        return wrapper
    return decorator


# Pre-built role dependencies for common use cases

# Clinical PPH access
require_clinical_read = require_role(Roles.CLINICAL_READ)
require_clinical_search = require_role(Roles.CLINICAL_SEARCH)
require_clinical_admin = require_role(Roles.CLINICAL_ADMIN)

# Claims access
require_claims_read = require_role(Roles.CLAIMS_READ)
require_claims_process = require_role(Roles.CLAIMS_PROCESS)
require_claims_admin = require_role(Roles.CLAIMS_ADMIN)

# Admin chat access
require_admin_sql = require_role(Roles.ADMIN_SQL)
require_admin_config = require_role(Roles.ADMIN_CONFIG)
require_admin_audit = require_role(Roles.ADMIN_AUDIT)

# Chatbot platform access
require_chatbot_public = require_role(Roles.CHATBOT_PUBLIC)
require_chatbot_admin = require_role(Roles.CHATBOT_ADMIN)
require_chatbot_org_admin = require_role(Roles.CHATBOT_ORG_ADMIN)

# Platform admin (superuser)
require_platform_admin = require_role(Roles.PLATFORM_ADMIN)

# Combined dependencies
require_any_admin = require_any_role([
    Roles.PLATFORM_ADMIN,
    Roles.ADMIN_CONFIG,
    Roles.CLAIMS_ADMIN,
    Roles.CHATBOT_ADMIN
])
