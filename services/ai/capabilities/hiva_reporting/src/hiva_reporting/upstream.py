"""
The two HTTP surfaces this package talks to for real rendering: admin_chat's PDF and PPTX export
routes (`app/api/v1/portal/export.py`, confirmed live via its own OpenAPI schema 2026-07-31 and
untouched by any in-flight work).

Authenticated by forwarding the caller's own bearer token, not a per-tenant credential: `export.py`
is gated by `require_org_member`, which accepts the *same* RS256 JWT shape (`org_id`/`org_role`
claims, issued by chatbot_platform via Vault Transit) that `shared.auth` already verifies at the
orchestrator's own front door. `CapabilityContext.bearer_token` exists precisely for this —
forwarded verbatim, never re-derived — so no connection/credential row is needed at all.
"""

from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 60.0


class UpstreamStatusError(Exception):
    def __init__(self, status_code: int, body_preview: str) -> None:
        super().__init__(f"export upstream returned {status_code}: {body_preview}")
        self.status_code = status_code
        self.body_preview = body_preview


class UpstreamUnreachable(Exception):
    pass


class ExportUpstream:
    def __init__(self, base_url: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    async def _export(
        self,
        path: str,
        *,
        bearer_token: str,
        title: str,
        subtitle: str | None,
        columns: list[str],
        data: list[dict[str, Any]],
    ) -> bytes:
        payload = {"title": title, "subtitle": subtitle, "columns": columns, "data": data}
        try:
            async with httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout) as client:
                resp = await client.post(
                    path, json=payload, headers={"Authorization": f"Bearer {bearer_token}"}
                )
        except httpx.HTTPError as exc:
            raise UpstreamUnreachable(str(exc)) from exc

        if resp.status_code >= 400:
            raise UpstreamStatusError(resp.status_code, resp.text[:300])
        return resp.content

    async def export_pdf(self, **kwargs: Any) -> bytes:
        return await self._export("/api/v1/portal/export/pdf", **kwargs)

    async def export_pptx(self, **kwargs: Any) -> bytes:
        return await self._export("/api/v1/portal/export/pptx", **kwargs)

    async def export_docx(self, **kwargs: Any) -> bytes:
        return await self._export("/api/v1/portal/export/docx", **kwargs)

    async def probe_health(self) -> tuple[bool, str]:
        """admin_chat's own service health route — unauthenticated, tenant-free."""
        try:
            async with httpx.AsyncClient(base_url=self._base_url, timeout=5.0) as client:
                resp = await client.get("/health")
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            return False, f"admin_chat is not reachable: {exc}"
        return True, "admin_chat responded to its health route."
