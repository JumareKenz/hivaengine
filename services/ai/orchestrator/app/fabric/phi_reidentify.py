"""
`data.reidentify` (ADR-011, ADR-012) — authorizes reversing a pseudonymized PHI token back to its
original value. The first capability in this codebase to ever set `requires_approval=True`
(confirmed: no other registered capability does — see ADR-012's Context), so every invocation
genuinely pauses for a real human decision via the capability-API-native approval flow
(`POST /api/v2/capabilities/approvals/{approval_id}/decide`) before `execute()` ever runs.

**HIVA Connect migration update:** this orchestrator (Contabo, not BAA-covered) no longer decrypts
the value itself. `execute()` mints a short-lived, single-use ticket (`app/core/phi_ticket.py`)
and hands it back — the CALLER redeems that ticket directly against the standalone resolver
service running on the HIVA Connect EC2 host (alongside its Postgres), which is the only place the
plaintext ever materializes. Everything that IS a decision — the role/approval gate below, and the
existence check in `execute()` — still happens here, since deciding who may see what is not PHI;
only the decrypt-and-return step moved. See docs/platform/adr/ADR-011's later updates for the full
trace of why.

Read-only with respect to stored data (`mutating=False`, matching `claimify.vet_claim`'s own
precedent that `mutating` tracks effect, not sensitivity) — but `requires_approval=True`
independently, because authorizing a token's reversal is exactly the kind of action that should
never happen on a hunch even though this process itself changes nothing in storage.

`required_roles=["org_admin", "phi_reidentify"]` (ADR-011 fast-follow) — `phi_reidentify` is a
narrower, per-org grant a platform admin can issue via chatbot_platform's
`PATCH /organizations/{id}` (`Organization.can_reidentify_phi`, threaded into the JWT's `roles`
claim alongside `org_role` at login/refresh — `shared/auth/vault_transit_signer.py`'s
`extra_roles`) without also granting every other org_admin-only capability. `is_authorized()`
(app/fabric/host.py) checks set intersection, so org_admin still works unchanged — this is
additive, not a narrowing of who could already invoke it."""

import time
import uuid
from typing import ClassVar

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.phi_ticket import mint_resolve_ticket
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import resolve_internal_tenant_id
from app.models.phi_token_vault import PhiTokenVault
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)


class ReidentifyInput(BaseModel):
    token: str = Field(min_length=1)
    reason: str = Field(min_length=1, description="Why this value needs to be reversed — recorded on the approval record.")


class ReidentifyOutput(BaseModel):
    ticket: str = Field(description="Single-use, short-lived — redeem it directly against resolve_url.")
    resolve_url: str
    expires_in_seconds: int


class ReidentifyCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.reidentify",
        version="0.1.0",
        title="Reverse a pseudonymized PHI value",
        description=(
            "Reverses a token produced by PHI de-identification (ADR-011) back to its original "
            "value. Requires human approval before executing — see "
            "POST /api/v2/capabilities/approvals/{approval_id}/decide."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "phi_reidentify"],
            mutating=False,
            requires_approval=True,
            requires_phi_access=True,
        ),
        tags=["phi", "de-identification", "privacy"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit"],
        documentation="docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
        input_model=ReidentifyInput,
        output_model=ReidentifyOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ReidentifyInput.model_validate(request.payload)
        started = time.monotonic()

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        if internal_tenant_id is None:
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service, so it has no "
                f"tokens to reverse.",
                tenant_id=ctx.tenant_id,
            )

        tenant_uuid = uuid.UUID(internal_tenant_id)

        # Existence-only check — never decrypts, just confirms the row is there, so an unknown
        # token still gets the same crisp "does not exist" error this capability always gave,
        # rather than minting a ticket that would only fail later at the resolver. A row's
        # existence is metadata, not PHI, so this is fine to check from Contabo.
        async with phi_vault_session() as session:
            exists = (
                await session.execute(
                    select(PhiTokenVault.token).where(
                        PhiTokenVault.tenant_id == tenant_uuid, PhiTokenVault.token == parsed.token
                    )
                )
            ).scalar_one_or_none()
        if exists is None:
            raise InvalidCapabilityInput(
                f"Token {parsed.token!r} does not exist for this tenant.", token=parsed.token
            )

        ticket = mint_resolve_ticket(tenant_uuid, [parsed.token], purpose="reidentify")

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            # `parsed.reason` is deliberately NOT echoed into `output` — it already lives on the
            # approval record (ADR-012). Unlike before the HIVA Connect migration, the revealed
            # value never exists in this response (or anywhere in this process) at all — only a
            # ticket the caller redeems directly against the resolver service.
            output=ReidentifyOutput(
                ticket=ticket.ticket,
                resolve_url=ticket.resolve_url,
                expires_in_seconds=ticket.expires_in_seconds,
            ).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(
            status=HealthStatus.HEALTHY, detail="Reads the HIVA Connect PHI vault; no upstream."
        )


def build_capabilities() -> list[ReidentifyCapability]:
    return [ReidentifyCapability()]
