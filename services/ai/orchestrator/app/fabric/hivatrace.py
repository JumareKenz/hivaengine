"""
HivaTrace (claims vetting / fraud detection) as a fabric capability.

Internally renamed from "Claimify" to avoid confusion with Claimify, the external HMO client this
capability is invoked on behalf of (see chatbot_platform_client.py and the CREDENTIAL_KEY below).
The capability's public name, `claimify.vet_claim`, is UNCHANGED by this rename — it is a published
API contract external callers already invoke, already on its own documented deprecation path to
`claims.validate` (docs/platform/PHASE2.md §2, docs/platform/RC1-REVIEW.md), and deliberately not
touched here.

This is the load-bearing proof for Phase 1's central claim. The connector-backed capabilities all
wrap objects that already lived inside the orchestrator; this one wraps a capability belonging to a
*different service* — chatbot_platform's `VettingEngine`, reachable only over HTTP — and it required
no change to that service at all. Its engine, its checks, its schemas and its route are untouched.

That matters beyond tidiness. The gap analysis found HivaTrace to be genuinely built and running but
completely disconnected from the orchestrator: real detection logic with no way to reach it
conversationally or as part of a larger workflow. Registering it here makes it callable through the
same uniform surface as every other capability, with the same auth, audit, context and event
handling — without a rewrite, and without moving code between services.

What is deliberately NOT done here: no re-implementation of any vetting check, no second copy of the
price/dosage/eligibility/drug-flag logic, no local claim data model. If a check changes upstream,
this capability serves the change automatically, because it holds none of that knowledge.
"""

import logging
import time
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, Field

from app.tools.internal.chatbot_platform_client import ChatbotPlatformClient, get_chatbot_platform_client
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)
from shared.fabric.ports import ResolvedSecret, SecretResolver

logger = logging.getLogger("hiva.fabric.hivatrace")

CREDENTIAL_KEY = "claimify"
"""Which per-tenant credential this capability needs — a tenant's chatbot_platform org API key,
stored in the same encrypted `connections` store every other connector uses."""


class VetClaimInput(BaseModel):
    claim_id: str = Field(min_length=1, description="Identifier of the claim to vet.")
    connection_id: str | None = Field(
        default=None,
        description="Which of the org's registered HIP database connections to read the claim from. "
        "Defaults to the org's configured default.",
    )
    include_ai_recommendation: bool = Field(
        default=True,
        description="Include the LLM-generated narrative recommendation. Disabling it is markedly "
        "faster, since the deterministic checks alone do not call a model.",
    )
    checks: list[str] | None = Field(
        default=None,
        description="Restrict to specific checks. Defaults to every check the upstream engine runs.",
    )


class VetClaimOutput(BaseModel):
    """The subset of the upstream response this capability commits to.

    Narrower than chatbot_platform's `VetClaimResponse` on purpose. This is a published contract that
    an SDK generates against and that versioning promises are made about, so it declares the fields
    callers can rely on and passes the rest through under `raw` rather than mirroring a large nested
    schema owned by another service. Mirroring it would create a second definition to keep in sync,
    and drift would surface here as a validation error rather than as the upstream change it is.
    """

    claim_id: str
    vetting_status: str = Field(description="Overall outcome: PASS | QUERY | REJECT.")
    checks: list[dict[str, Any]] = Field(default_factory=list)
    ai_recommendation: dict[str, Any] | None = None
    vetting_id: str | None = Field(default=None, description="Upstream identifier for this vetting run.")
    raw: dict[str, Any] = Field(
        default_factory=dict,
        description="The complete upstream response, including claim summary and metadata.",
    )


class HivaTraceCapability:
    """Vets a claim by delegating to chatbot_platform's existing vetting route."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claimify.vet_claim",
        version="1.0.0",
        title="Vet an insurance claim",
        description=(
            "Run deterministic vetting checks (price, dosage, eligibility, drug flags) against a "
            "claim, with an optional AI-generated recommendation. Delegates to chatbot_platform's "
            "vetting engine; read-only with respect to claim data."
        ),
        category="verification",
        stability=Stability.BETA,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            # Read-only: the upstream route performs read-only analysis of a claim (its own
            # docstring), so no approval gate applies. It reaches an external service, but reaching
            # out is not the same as changing something — `mutating` tracks effect, not egress.
            mutating=False,
            requires_approval=False,
        ),
        tags=["claims", "vetting", "fraud-detection"],
        owner="chatbot-platform",
        domain=CapabilityDomain.REVENUE_INTELLIGENCE,
        supported_healthcare_domains=["revenue_cycle_management", "payer_claims_review"],
        documentation="docs/platform/PHASE2.md §4 (Phase 2A — Claims Intelligence)",
        input_model=VetClaimInput,
        output_model=VetClaimOutput,
    )

    def __init__(
        self,
        secrets: SecretResolver,
        client: ChatbotPlatformClient | None = None,
    ) -> None:
        self._secrets = secrets
        self._client = client or get_chatbot_platform_client()

    async def _api_key(self, ctx: CapabilityContext) -> str:
        resolved: ResolvedSecret = await self._secrets.resolve(ctx.tenant_id, CREDENTIAL_KEY)
        if not resolved.secret:
            # A missing credential is a configuration problem for this tenant, not an outage, and
            # not something a retry fixes — so it is 403 rather than 503, with a message naming what
            # to register.
            raise PermissionDenied(
                "This tenant has no Claimify credential configured. Register a chatbot_platform org "
                "API key via POST /api/v2/connections with connector_type='claimify'.",
                tenant_id=ctx.tenant_id,
            )
        return resolved.secret

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = VetClaimInput.model_validate(request.payload)
        api_key = await self._api_key(ctx)
        started = time.monotonic()

        try:
            response = await self._client.vet_claim(
                api_key=api_key,
                claim_id=parsed.claim_id,
                connection_id=parsed.connection_id or ctx.connection_id,
                include_ai_recommendation=parsed.include_ai_recommendation,
                checks=parsed.checks,
            )
        except httpx.HTTPStatusError as exc:
            raise self._translate_status_error(exc, parsed) from exc
        except httpx.HTTPError as exc:
            raise CapabilityUnavailable(
                f"chatbot_platform could not be reached for claim vetting: {exc}",
                upstream="chatbot_platform",
            ) from exc

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=VetClaimOutput(
                claim_id=response.get("claim_id", parsed.claim_id),
                vetting_status=response.get("vetting_status", "UNKNOWN"),
                checks=response.get("checks") or [],
                ai_recommendation=response.get("ai_recommendation"),
                vetting_id=(response.get("metadata") or {}).get("vetting_id"),
                raw=response,
            ).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    def _translate_status_error(self, exc: httpx.HTTPStatusError, parsed: VetClaimInput) -> Exception:
        """Maps the upstream route's documented status codes onto the fabric's error vocabulary, so
        a caller gets an actionable failure instead of a generic 502 wrapping someone else's status.

        The upstream contract (chatbot_platform/app/api/v1/vetting.py) documents: 400 invalid
        request, 401 missing/invalid API key, 404 claim not found, 422 database connection
        unavailable or query failed, 429 rate limited.
        """
        status = exc.response.status_code

        if status == 404:
            return InvalidCapabilityInput(
                f"Claim {parsed.claim_id!r} was not found in the tenant's connected database.",
                claim_id=parsed.claim_id,
            )
        if status in (400, 422):
            # 422 upstream means "the claim database was unreachable or the query failed", which is
            # an availability problem despite the 4xx status — worth a retry, unlike a 400.
            if status == 422:
                return CapabilityUnavailable(
                    "The tenant's claim database could not be queried for vetting.",
                    upstream="chatbot_platform",
                )
            return InvalidCapabilityInput(f"The vetting request was rejected: {exc.response.text[:300]}")
        if status in (401, 403):
            return PermissionDenied(
                "The tenant's Claimify credential was rejected by chatbot_platform (invalid, "
                "expired, or revoked API key).",
            )
        if status == 429:
            return CapabilityUnavailable(
                "chatbot_platform rate-limited the vetting request.", upstream="chatbot_platform"
            )

        logger.warning("Unexpected status %s from chatbot_platform vetting route", status)
        return CapabilityUnavailable(
            f"chatbot_platform returned an unexpected status {status} for claim vetting.",
            upstream="chatbot_platform",
        )

    async def health(self) -> CapabilityHealth:
        """Probes chatbot_platform's own vetting health route (`GET /api/v1/vetting/health`, which
        exists and is unauthenticated) rather than reporting a hardcoded status.

        This is a genuine upstream check, unlike ConnectorCapability's — it is possible here because
        the route needs no tenant credential.
        """
        from app.core.config import settings
        from app.tools.internal.http_client import new_client

        try:
            async with new_client(settings.CHATBOT_PLATFORM_BASE_URL, timeout=5.0) as client:
                resp = await client.get("/api/v1/vetting/health")
                resp.raise_for_status()
        except Exception as exc:
            return CapabilityHealth(
                status=HealthStatus.UNHEALTHY,
                detail=f"chatbot_platform's vetting route is not reachable: {exc}",
                upstream={"chatbot_platform": "unreachable"},
            )

        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail="chatbot_platform's vetting route responded.",
            upstream={"chatbot_platform": "healthy"},
        )
