"""
Platform-admin authorization for routes that act across every tenant at once (capability
enable/disable/rollback — `app/api/v2/capabilities.py`'s admin routes).

Needs no new authentication mechanism, only a new authorization check on top of the one that
already exists. Confirmed by reading `get_current_user` (`app/core/auth.py:107-109`) before writing
this: `UserContext.roles` is already built as `list(token_data.roles)` — the raw JWT `roles`
array — before `org_role` is appended, so a token minted with `"roles": ["platform:admin"]` is
already fully recognized end-to-end today. And `app/fabric/host.py`'s `effective_roles()` already
calls `shared.auth.RoleHierarchy.get_effective_roles()`, which already expands `Roles.PLATFORM_ADMIN`.

No token issuer in this environment mints `platform:admin` tokens yet — that is a real, separate
gap (chatbot_platform's VaultTransitSigner only emits org-scoped claims today) outside this
service's control, and outside this change's scope. This dependency is what a future issuer's
token would need to satisfy; it is not itself the issuer.
"""

from fastapi import Depends, HTTPException, status

from app.core.auth import get_current_user
from app.core.graph_state import UserContext
from app.fabric.host import effective_roles

PLATFORM_ADMIN_ROLE = "platform:admin"


async def require_platform_admin(user: UserContext = Depends(get_current_user)) -> UserContext:
    """A stricter check layered on top of `get_current_user`, not a replacement for it — the
    token must still be a real, verified RS256 credential; this only additionally requires the
    platform-wide role, which no org-scoped `org_admin`/`org_viewer` claim satisfies."""
    if PLATFORM_ADMIN_ROLE not in effective_roles(user.roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This action requires the {PLATFORM_ADMIN_ROLE!r} role, which this token does not carry.",
        )
    return user
