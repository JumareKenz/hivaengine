"""
Shared machinery for every claims.* capability: credential resolution, the upstream round-trip,
and translation of upstream failures into the fabric's typed error vocabulary.

Imports only `shared.fabric` (the platform contract layer) plus this package — never any
service's `app.*` — per ADR-008. The tenant's credential is the same `claimify` connection row
HivaTraceCapability already uses: one credential, however many capabilities consume it. A tenant
who has configured Claimify is immediately entitled to the whole claims family.
"""

import time
from datetime import datetime
from typing import Any

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityHealth,
    CapabilityResult,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.ports import SecretResolver

from hiva_claims_intelligence.upstream import (
    UpstreamStatusError,
    UpstreamUnreachable,
    VettingUpstream,
)

CREDENTIAL_KEY = "claimify"
"""Deliberately identical to HivaTraceCapability's — see module docstring."""


class ClaimsCapabilityBase:
    """Not a Capability itself (no descriptor); subclasses declare their own descriptor and
    execute(). Composition of behavior via plain methods, not an inheritance hierarchy of
    partially-abstract execute() templates — each capability's execute() stays readable
    top-to-bottom."""

    def __init__(self, secrets: SecretResolver, upstream: VettingUpstream) -> None:
        self._secrets = secrets
        self._upstream = upstream

    async def _api_key(self, ctx: CapabilityContext) -> str:
        resolved = await self._secrets.resolve(ctx.tenant_id, CREDENTIAL_KEY)
        if not resolved.secret:
            raise PermissionDenied(
                "This tenant has no Claimify credential configured. Register a chatbot_platform "
                "org API key via POST /api/v2/connections with connector_type='claimify'.",
                tenant_id=ctx.tenant_id,
            )
        return resolved.secret

    async def _vet(
        self,
        ctx: CapabilityContext,
        *,
        claim_id: str,
        connection_id: str | None,
        checks: list[str] | None,
        include_ai_recommendation: bool = False,
    ) -> dict[str, Any]:
        api_key = await self._api_key(ctx)
        try:
            return await self._upstream.vet_claim(
                api_key=api_key,
                claim_id=claim_id,
                connection_id=connection_id or ctx.connection_id,
                include_ai_recommendation=include_ai_recommendation,
                checks=checks,
            )
        except UpstreamStatusError as exc:
            raise _translate(exc, claim_id) from exc
        except UpstreamUnreachable as exc:
            raise CapabilityUnavailable(
                f"chatbot_platform could not be reached for claim vetting: {exc}",
                upstream="chatbot_platform",
            ) from exc

    async def _list_claims(
        self, ctx: CapabilityContext, *, since: datetime, limit: int
    ) -> dict[str, Any]:
        api_key = await self._api_key(ctx)
        try:
            return await self._upstream.list_claims(api_key=api_key, since=since, limit=limit)
        except UpstreamStatusError as exc:
            raise _translate_list_claims(exc) from exc
        except UpstreamUnreachable as exc:
            raise CapabilityUnavailable(
                f"chatbot_platform could not be reached for claim discovery: {exc}",
                upstream="chatbot_platform",
            ) from exc

    def _result(
        self, output: dict[str, Any], ctx: CapabilityContext, started: float
    ) -> CapabilityResult:
        descriptor = type(self).descriptor  # type: ignore[attr-defined]
        return CapabilityResult(
            success=True,
            capability=descriptor.name,
            version=descriptor.version,
            output=output,
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        ok, detail = await self._upstream.probe_health()
        return CapabilityHealth(
            status=HealthStatus.HEALTHY if ok else HealthStatus.UNHEALTHY,
            detail=detail,
            upstream={"chatbot_platform": "healthy" if ok else "unreachable"},
        )


def _translate(exc: UpstreamStatusError, claim_id: str) -> Exception:
    """Same status mapping HivaTraceCapability established (its docstring documents the upstream
    route's contract: 400 invalid, 401 bad key, 404 claim not found, 422 claim DB unreachable,
    429 rate limited). Kept behavior-identical so a caller migrating from claimify.vet_claim to
    claims.* sees the same error taxonomy for the same upstream condition."""
    status = exc.status_code
    if status == 404:
        return InvalidCapabilityInput(
            f"Claim {claim_id!r} was not found in the tenant's connected database.",
            claim_id=claim_id,
        )
    if status == 422:
        return CapabilityUnavailable(
            "The tenant's claim database could not be queried for vetting.",
            upstream="chatbot_platform",
        )
    if status == 400:
        return InvalidCapabilityInput(f"The vetting request was rejected: {exc.body_preview}")
    if status in (401, 403):
        return PermissionDenied(
            "The tenant's Claimify credential was rejected by chatbot_platform (invalid, "
            "expired, or revoked API key)."
        )
    if status == 429:
        return CapabilityUnavailable(
            "chatbot_platform rate-limited the vetting request.", upstream="chatbot_platform"
        )
    return CapabilityUnavailable(
        f"chatbot_platform returned an unexpected status {status} for claim vetting.",
        upstream="chatbot_platform",
    )


def _translate_list_claims(exc: UpstreamStatusError) -> Exception:
    """GET /vetting/claims has a different error shape than /vetting/claim: no claim_id (so no
    404), and its 422 means "this org has no hip_agency_id link" rather than "claim DB
    unreachable" — a real, distinct config gap worth its own message."""
    status = exc.status_code
    if status == 422:
        return CapabilityUnavailable(
            "This tenant's org is not linked to a HIP agency, so claims cannot be discovered "
            "automatically yet. Link it via chatbot_platform's PATCH /organizations/{id}.",
            upstream="chatbot_platform",
        )
    if status == 400:
        return InvalidCapabilityInput(f"The claim listing request was rejected: {exc.body_preview}")
    if status in (401, 403):
        return PermissionDenied(
            "The tenant's Claimify credential was rejected by chatbot_platform (invalid, "
            "expired, or revoked API key)."
        )
    if status == 429:
        return CapabilityUnavailable(
            "chatbot_platform rate-limited the claim listing request.", upstream="chatbot_platform"
        )
    return CapabilityUnavailable(
        f"chatbot_platform returned an unexpected status {status} for claim listing.",
        upstream="chatbot_platform",
    )
