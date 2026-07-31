"""
The one HTTP surface this package talks to: chatbot_platform's public chat route.

Confirmed by direct inspection (docs/platform/PHASE2.md §6, 2026-07-31) to be the *only* retrieval
surface chatbot_platform exposes over HTTP — `hybrid_retrieve()` is an internal function, not a
route, and `app/services/rag_engine.py` carries uncommitted in-flight work that this package must
not touch to add one. `research.query`'s `documents` connector already calls this same route; this
package calls it too, deliberately, rather than inventing a second path to the same data.

The route is unauthenticated by design (identified only by the chatbot's slug — a public
website-widget embed surface, per its own module docstring in chatbot_platform). A tenant's
"documents" connection config (`chatbot_slug`) is the entire access control being gated on here,
matching exactly what `ConnectorCapability`'s `documents` wrapping already relies on.
"""

from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 60.0


class UpstreamStatusError(Exception):
    def __init__(self, status_code: int, body_preview: str) -> None:
        super().__init__(f"chat upstream returned {status_code}: {body_preview}")
        self.status_code = status_code
        self.body_preview = body_preview


class UpstreamUnreachable(Exception):
    pass


class ChatUpstream:
    def __init__(self, base_url: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    async def chat(
        self,
        *,
        slug: str,
        message: str,
        conversation_id: str | None = None,
        channel: str = "orchestrator",
    ) -> dict[str, Any]:
        payload = {"message": message, "conversation_id": conversation_id, "channel": channel}
        try:
            async with httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout) as client:
                # Mount path confirmed against the live include chain by
                # app/tools/internal/chatbot_platform_client.py's own docstring: query.py's router
                # carries its own "/chat" prefix nested under api/v1's "/api/v1" — full path
                # /api/v1/chat/{slug}, not /chat/{slug}.
                resp = await client.post(f"/api/v1/chat/{slug}", json=payload)
        except httpx.HTTPError as exc:
            raise UpstreamUnreachable(str(exc)) from exc

        if resp.status_code >= 400:
            raise UpstreamStatusError(resp.status_code, resp.text[:300])
        return resp.json()

    async def probe_health(self) -> tuple[bool, str]:
        """Probes chatbot_platform's own service-level health route (`GET /api/v1/health`) —
        unauthenticated and tenant-free (confirmed live, 2026-07-31: reports
        {"status":"healthy","database":"connected","qdrant":{...}}), unlike the per-slug chat
        config route this package's actual capability uses, which needs a real tenant slug and
        therefore cannot back a tenant-free health() per the fabric's contract."""
        try:
            async with httpx.AsyncClient(base_url=self._base_url, timeout=5.0) as client:
                resp = await client.get("/api/v1/health")
                resp.raise_for_status()
                body = resp.json()
        except httpx.HTTPError as exc:
            return False, f"chatbot_platform is not reachable: {exc}"
        if body.get("status") != "healthy":
            return False, f"chatbot_platform reports status={body.get('status')!r}"
        return True, "chatbot_platform's service health route reports healthy."
