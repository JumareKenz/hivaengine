"""
Two distinct downstream auth patterns exist in HIVA today, confirmed by direct inspection of
chatbot_platform/app/services/event_emitter.py, admin_chat/app/core/connection_manager.py, and
admin_chat/app/api/v2/routes.py — this module gives each its own explicit helper instead of
picking one and misusing it for both:

1. **Internal, service-to-service, no end user involved** (e.g. a loopback-only route guarded
   by `_require_internal` in chatbot_platform/app/api/internal/credentials.py): header
   `X-Internal-Secret`, value must match the target service's INTERNAL_BRIDGE_SECRET.

2. **Platform API, org-scoped, key-authenticated** (admin_chat's `POST /api/v2/platform/query`,
   guarded by `require_platform_api_key`): header `X-API-Key`, an org's own platform key —
   this is what the domain-agnostic Universal SQL connector uses.

A third pattern — user-JWT-scoped routes (e.g. admin_chat's DHIS2 nlq routes, guarded by
`require_org_member`) — isn't a "service" call at all; it's the orchestrator acting *as* the
signed-in user, so it forwards that user's own bearer token rather than either secret above.
See connectors/dhis2.py.
"""

import httpx

from app.core.config import settings


def internal_headers() -> dict[str, str]:
    if not settings.INTERNAL_BRIDGE_SECRET:
        raise RuntimeError(
            "INTERNAL_BRIDGE_SECRET is not configured — cannot call internal-only routes."
        )
    return {"X-Internal-Secret": settings.INTERNAL_BRIDGE_SECRET}


def platform_api_key_headers(api_key: str) -> dict[str, str]:
    return {"X-API-Key": api_key}


def user_bearer_headers(bearer_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {bearer_token}"}


def new_client(base_url: str, *, timeout: float | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base_url, timeout=timeout or settings.HTTP_TIMEOUT_SECONDS)
