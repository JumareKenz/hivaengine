"""
Real RS256 JWT verification via shared/auth (shared.auth.jwt_provider.JWTProvider), replacing
the Phase A dev-stub that trusted client-supplied X-Tenant-Id/X-User-Id headers outright.

Tokens are issued by chatbot_platform (Port 8400) via Vault Transit — this service only ever
verifies with the public key (JWT_PUBLIC_KEY_PATH), matching admin_chat's and chatbot_platform's
own verification-only setup (their app/core/config.py declare the same key path and issuer).
No Vault access is needed here; that's the issuer's job.

Real claims shape (confirmed via admin_chat/app/api/v1/agency/auth.py's docstring and the
VaultTransitSigner that mints them):
    {"sub": "...", "org_id": "...", "org_role": "org_admin"|"org_viewer", "org_name": "...",
     "state_code": "...", "exp": ..., "iat": ..., "iss": "hiva-auth", "jti": "...", "type": "access"}

shared.auth.TokenData originally dropped org_role/org_name (its `roles`/`full_name` fields target
a different, individual-user token shape used elsewhere) — extended in shared/auth/models.py and
jwt_provider.py's `_payload_to_token_data` to also capture them, rather than re-deriving org_role
by hand-decoding the token a second time here.

No development-mode header-trust bypass — matching admin_chat's agency auth module ("NO
development-mode bypass. If the public key is missing the service refuses all requests
immediately with HTTP 503."). Mint real test tokens against /opt/hiva/keys/jwt-test-private.pem
(NOT the same keypair as the live jwt-public.pem — verified during development) for local testing.
"""

import logging
from pathlib import Path

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError

from app.core.config import settings
from app.core.graph_state import UserContext

logger = logging.getLogger("hiva.orchestrator.auth")

_bearer = HTTPBearer(auto_error=False)


_provider = None  # lazy singleton — see _get_provider(); matches get_model_router()/
# get_tool_registry()'s pattern elsewhere in this codebase, rather than resolving shared.auth at
# module-import time. That matters here specifically: unlike a plain "nice to avoid the import
# cost" deferral, resolving eagerly at import time would silently and *permanently* fail closed
# if this module is ever imported before app/core/bootstrap.py has put shared/ on sys.path
# (bootstrap only runs first by virtue of being main.py's first import — a fragile ordering
# assumption to bake into a security-critical path).


def _get_provider():
    global _provider
    if _provider is not None:
        return _provider

    from shared.auth.jwt_provider import JWTProvider

    path = Path(settings.JWT_PUBLIC_KEY_PATH)
    if not path.exists():
        raise RuntimeError(
            f"RS256 public key not found at {path}. Ensure JWT_PUBLIC_KEY_PATH is configured "
            "and the key file exists before serving requests."
        )
    _provider = JWTProvider(public_key=path.read_text(), issuer=settings.JWT_ISSUER)
    logger.info("RS256 public key loaded from %s", settings.JWT_PUBLIC_KEY_PATH)
    return _provider


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> UserContext:
    try:
        provider = _get_provider()
    except Exception as exc:  # noqa: BLE001 — fail closed per request, not permanently at import
        logger.critical("JWT verification unavailable: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not available (JWT public key not configured).",
        )
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization: Bearer <token> header.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        token_data = provider.decode_token(credentials.credentials, allowed_types=["access"])
    except ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not token_data.organization_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is missing the org_id claim.",
        )

    roles = list(token_data.roles)
    if token_data.org_role and token_data.org_role not in roles:
        roles.append(token_data.org_role)

    return UserContext(
        user_id=token_data.user_id,
        tenant_id=token_data.organization_id,
        roles=roles,
        display_name=token_data.organization_name,
        bearer_token=credentials.credentials,
    )
