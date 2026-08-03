"""
Authentication Models

Core data models for users, tokens, and role hierarchies.
"""

from datetime import datetime
from enum import Enum
from typing import List, Optional, Set, Dict
from pydantic import BaseModel, Field, field_validator


class Roles(str, Enum):
    """
    Standard role definitions for HIVA services.
    
    Roles follow the pattern: domain:action
    - clinical:read - Read Clinical PPH documents
    - clinical:search - Search clinical knowledge base
    - claims:read - View claims data
    - claims:process - Process/approve claims
    - claims:admin - Full claims administration
    - admin:sql - Execute SQL queries (admin chat)
    - admin:config - Modify system configuration
    - chatbot:public - Public chatbot access
    - chatbot:admin - Manage chatbot configurations
    - platform:admin - Super-admin (all services)
    """
    # Clinical PPH roles
    CLINICAL_READ = "clinical:read"
    CLINICAL_SEARCH = "clinical:search"
    CLINICAL_ADMIN = "clinical:admin"
    
    # Claims automation roles
    CLAIMS_READ = "claims:read"
    CLAIMS_PROCESS = "claims:process"
    CLAIMS_ADMIN = "claims:admin"
    
    # Admin chat roles
    ADMIN_SQL = "admin:sql"
    ADMIN_CONFIG = "admin:config"
    ADMIN_AUDIT = "admin:audit"
    
    # Chatbot platform roles
    CHATBOT_PUBLIC = "chatbot:public"
    CHATBOT_ADMIN = "chatbot:admin"
    CHATBOT_ORG_ADMIN = "chatbot:org_admin"
    
    # Platform-wide roles
    PLATFORM_ADMIN = "platform:admin"
    PLATFORM_READ = "platform:read"


class User(BaseModel):
    """
    Authenticated user model.
    
    Represents a user after successful authentication.
    Contains identity information and permissions.
    """
    user_id: str = Field(..., description="Unique user identifier")
    username: Optional[str] = Field(None, description="Human-readable username")
    email: Optional[str] = Field(None, description="User email address")
    full_name: Optional[str] = Field(None, description="User full name")
    roles: List[str] = Field(default_factory=list, description="Assigned roles")
    state_code: Optional[str] = Field(None, description="State/tenant code (e.g., OSU, ZAM)")
    organization_id: Optional[str] = Field(None, description="Organization identifier")
    auth_method: str = Field("jwt", description="Authentication method used")
    authenticated_at: datetime = Field(default_factory=datetime.utcnow)
    
    @field_validator('roles', mode='before')
    @classmethod
    def ensure_list(cls, v):
        """Ensure roles is always a list"""
        if isinstance(v, str):
            return [v]
        return v or []
    
    def has_role(self, role: str) -> bool:
        """Check if user has a specific role"""
        return role in self.roles
    
    def has_any_role(self, roles: List[str]) -> bool:
        """Check if user has any of the specified roles"""
        return any(r in self.roles for r in roles)
    
    def has_all_roles(self, roles: List[str]) -> bool:
        """Check if user has all specified roles"""
        return all(r in self.roles for r in roles)
    
    def is_admin(self) -> bool:
        """Check if user is a platform admin"""
        return Roles.PLATFORM_ADMIN in self.roles
    
    def is_state_user(self, state_code: str) -> bool:
        """Check if user belongs to a specific state"""
        return self.state_code is None or self.state_code.upper() == state_code.upper()
    
    def __repr__(self) -> str:
        return f"User(user_id={self.user_id}, roles={self.roles}, state={self.state_code})"


class TokenData(BaseModel):
    """
    JWT token data extracted from a validated token.
    
    This is the internal representation after JWT validation.
    """
    user_id: str = Field(..., description="Subject claim from JWT")
    username: Optional[str] = Field(None)
    email: Optional[str] = Field(None)
    full_name: Optional[str] = Field(None)
    roles: List[str] = Field(default_factory=list)
    state_code: Optional[str] = Field(None)
    organization_id: Optional[str] = Field(None)
    organization_name: Optional[str] = Field(None, description="org_name claim (org-scoped tokens)")
    org_role: Optional[str] = Field(
        None, description="org_role claim (org-scoped tokens, e.g. org_admin/org_viewer) — "
        "distinct from `roles`, which is the domain:action permission list used by individual-"
        "user tokens; org-scoped tokens (chatbot_platform's VaultTransitSigner) carry this "
        "single role claim instead"
    )
    issued_at: Optional[datetime] = Field(None)
    expires_at: Optional[datetime] = Field(None)
    token_id: Optional[str] = Field(None, description="JWT ID for tracking")
    
    def to_user(self, auth_method: str = "jwt") -> User:
        """Convert TokenData to User"""
        return User(
            user_id=self.user_id,
            username=self.username,
            email=self.email,
            full_name=self.full_name,
            roles=self.roles,
            state_code=self.state_code,
            organization_id=self.organization_id,
            auth_method=auth_method
        )


class RoleHierarchy:
    """
    Role hierarchy definition.
    
    Higher roles implicitly include lower role permissions.
    For example, claims:admin includes claims:process and claims:read.
    """
    
    HIERARCHY: Dict[str, Set[str]] = {
        # Platform admin includes everything
        Roles.PLATFORM_ADMIN: {
            Roles.ADMIN_CONFIG, Roles.ADMIN_SQL, Roles.ADMIN_AUDIT,
            Roles.CLAIMS_ADMIN, Roles.CLINICAL_ADMIN, Roles.CHATBOT_ADMIN
        },
        
        # Claims admin includes claims process and read
        Roles.CLAIMS_ADMIN: {Roles.CLAIMS_PROCESS, Roles.CLAIMS_READ},
        Roles.CLAIMS_PROCESS: {Roles.CLAIMS_READ},
        
        # Clinical admin includes clinical read and search
        Roles.CLINICAL_ADMIN: {Roles.CLINICAL_SEARCH, Roles.CLINICAL_READ},
        Roles.CLINICAL_SEARCH: {Roles.CLINICAL_READ},
        
        # Chatbot admin includes public access
        Roles.CHATBOT_ADMIN: {Roles.CHATBOT_PUBLIC},
        
        # Admin config includes audit
        Roles.ADMIN_CONFIG: {Roles.ADMIN_AUDIT},
    }
    
    @classmethod
    def get_effective_roles(cls, roles: List[str]) -> Set[str]:
        """
        Get all effective roles including inherited ones.
        
        Args:
            roles: List of directly assigned roles
            
        Returns:
            Set of all roles (direct + inherited)
        """
        effective = set(roles)
        
        # Iterate until no new roles are added
        changed = True
        while changed:
            changed = False
            for role in list(effective):
                if role in cls.HIERARCHY:
                    inherited = cls.HIERARCHY[role]
                    new_roles = inherited - effective
                    if new_roles:
                        effective.update(new_roles)
                        changed = True
        
        return effective
    
    @classmethod
    def has_role_effective(cls, user_roles: List[str], required_role: str) -> bool:
        """
        Check if user has a role (including inherited).
        
        Args:
            user_roles: User's directly assigned roles
            required_role: Role to check for
            
        Returns:
            True if user has the role directly or through inheritance
        """
        effective = cls.get_effective_roles(user_roles)
        return required_role in effective


class JWTPayload(BaseModel):
    """
    Standard JWT payload structure.
    
    Follows RFC 7519 with HIVA-specific claims.
    """
    # RFC 7519 standard claims
    sub: str = Field(..., description="Subject - user ID")
    iss: Optional[str] = Field(None, description="Issuer")
    aud: Optional[str] = Field(None, description="Audience")
    exp: int = Field(..., description="Expiration time (Unix timestamp)")
    nbf: Optional[int] = Field(None, description="Not before (Unix timestamp)")
    iat: int = Field(..., description="Issued at (Unix timestamp)")
    jti: Optional[str] = Field(None, description="JWT ID - unique token identifier")
    
    # HIVA custom claims
    roles: List[str] = Field(default_factory=list, description="User roles")
    state_code: Optional[str] = Field(None, description="State/tenant code")
    org_id: Optional[str] = Field(None, description="Organization ID")
    username: Optional[str] = Field(None, description="Username")
    email: Optional[str] = Field(None, description="Email address")
    
    class Config:
        populate_by_name = True


class TokenPair(BaseModel):
    """
    Access token and refresh token pair.
    """
    access_token: str = Field(..., description="Short-lived access token (1 hour)")
    refresh_token: str = Field(..., description="Long-lived refresh token (24 hours)")
    token_type: str = Field("bearer", description="Token type")
    expires_in: int = Field(3600, description="Access token lifetime in seconds")
    
    
class AuthContext(BaseModel):
    """
    Authentication context for request handling.
    
    Contains both the authenticated user and raw token data
    for audit logging and debugging.
    """
    user: User
    token_data: Optional[TokenData] = None
    raw_token: Optional[str] = None
    auth_method: str = "jwt"
    trace_id: Optional[str] = None
