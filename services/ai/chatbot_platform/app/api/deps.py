"""Shared API dependencies."""

from app.core.database import get_db
from app.core.security import get_current_org, require_platform_admin, require_scoped_org

__all__ = ["get_db", "get_current_org", "require_platform_admin", "require_scoped_org"]
