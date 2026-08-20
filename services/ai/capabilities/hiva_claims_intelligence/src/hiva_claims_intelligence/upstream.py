"""
The one HTTP surface this package talks to: chatbot_platform's existing claims-vetting route.

Phase 2A's central reuse decision (docs/platform/PHASE2.md §4): the vetting engine — its data
loader, its four deterministic checks, its historical-stats thresholds, its provider-risk
routing — is running, tested, and owned by chatbot_platform. Nothing in this package
re-implements any of it. Every capability here is either a *projection* of one upstream vetting
run (restricting `checks`, then interpreting the typed findings) or a *derivation* over its
output (scoring, financial impact) — logic that did not exist anywhere before and therefore
belongs to this package, not to the engine.

The wire contract is the one already proven by the orchestrator's HivaTraceCapability:
`POST {base}/api/v1/vetting/claim` with the tenant's own chatbot_platform org API key in
`X-API-Key` — vetting stays scoped to the org that owns the claim; this package never gains
blanket access. The mount path is confirmed against chatbot_platform's live include chain
(vetting router prefix "/vetting" under api_router prefix "/api/v1"), not assumed.
"""

from datetime import datetime
from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 90.0
"""Generous because a full vetting run may include an LLM recommendation upstream. Individual
capabilities that disable the LLM enforce tighter ceilings via their descriptor's
`timeout_seconds`, which the CapabilityHost applies with asyncio.wait_for regardless of what
this client would tolerate."""


class UpstreamStatusError(Exception):
    """The vetting route answered with an HTTP error status. Carries enough for the capability
    layer to translate into the fabric's typed error vocabulary without re-parsing anything."""

    def __init__(self, status_code: int, body_preview: str) -> None:
        super().__init__(f"vetting upstream returned {status_code}: {body_preview}")
        self.status_code = status_code
        self.body_preview = body_preview


class UpstreamUnreachable(Exception):
    """The vetting route could not be reached at all (DNS, refused, timeout)."""


class VettingUpstream:
    """Minimal async client for the vetting route. One instance is shared by the whole claims
    family (constructed once in the registration factory), so base-URL configuration lives in
    exactly one place."""

    def __init__(self, base_url: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    @property
    def base_url(self) -> str:
        return self._base_url

    async def vet_claim(
        self,
        *,
        api_key: str,
        claim_id: str,
        connection_id: str | None = None,
        include_ai_recommendation: bool = False,
        checks: list[str] | None = None,
    ) -> dict[str, Any]:
        """Runs the upstream vetting engine, optionally restricted to specific checks.

        `include_ai_recommendation` defaults to False here — the opposite of the upstream
        route's default — because every *derived* capability in this family consumes only the
        deterministic check results, and paying for an LLM call whose output would be discarded
        is waste. `claims.validate` opts back in explicitly.
        """
        payload: dict[str, Any] = {
            "claim_id": claim_id,
            "options": {"include_ai_recommendation": include_ai_recommendation},
        }
        if connection_id:
            payload["connection_id"] = connection_id
        if checks:
            payload["options"]["checks"] = checks

        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.post(
                    "/api/v1/vetting/claim", json=payload, headers={"X-API-Key": api_key}
                )
        except httpx.HTTPError as exc:
            raise UpstreamUnreachable(str(exc)) from exc

        if resp.status_code >= 400:
            raise UpstreamStatusError(resp.status_code, resp.text[:300])
        return resp.json()

    async def list_claims(self, *, api_key: str, since: datetime, limit: int) -> dict[str, Any]:
        """Discovers recent claims for the tenant's linked HIP agency (GET /vetting/claims) — the
        route that closes the "no upstream route exists to list a tenant's whole claim book" gap
        `revenue_integrity.portfolio_report` documents. Same `X-API-Key` scoping as `vet_claim`;
        the upstream route itself resolves the org's `hip_agency_id`, this client never sees it.
        """
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.get(
                    "/api/v1/vetting/claims",
                    params={"since": since.isoformat(), "limit": limit},
                    headers={"X-API-Key": api_key},
                )
        except httpx.HTTPError as exc:
            raise UpstreamUnreachable(str(exc)) from exc

        if resp.status_code >= 400:
            raise UpstreamStatusError(resp.status_code, resp.text[:300])
        return resp.json()

    async def probe_health(self) -> tuple[bool, str]:
        """Probes the vetting route's own unauthenticated health endpoint — a genuine upstream
        check, the same one HivaTraceCapability uses."""
        try:
            async with httpx.AsyncClient(base_url=self._base_url, timeout=5.0) as client:
                resp = await client.get("/api/v1/vetting/health")
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            return False, f"chatbot_platform's vetting route is not reachable: {exc}"
        return True, "chatbot_platform's vetting route responded."
