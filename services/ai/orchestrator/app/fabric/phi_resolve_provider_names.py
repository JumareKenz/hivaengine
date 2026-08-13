"""
`data.resolve_provider_names` (HIVA Connect migration, reidentification path) — authorizes
resolving a BATCH of `provider_identifier` tokens (e.g. a "Provider Name" column on an uploaded
structured dataset) back to their real values, for routine display — a report saying "Dr. Nguyen's
documentation time rose 15%" instead of a raw `phi_tok_...` string.

Deliberately NOT `data.reidentify` widened to accept a list. The two capabilities protect two
different risk profiles and must not share a gate:

- `data.reidentify` (app/fabric/phi_reidentify.py) — single token, human-approved, any
  classification (realistically patient identifiers) — "a compliance officer clicks reveal on a
  specific token" (ADR-012). Unchanged by this capability's existence.
- `data.resolve_provider_names` — batched, `requires_approval=False` (routine reporting cannot
  require a human to approve every render), but hard-locked to `provider_identifier` by an
  explicit classification check in `execute()`, not just a role check. A clinician's own
  professional name in an efficiency report is a materially lower-risk disclosure than a patient
  identifier, and this capability structurally cannot become a second way to reveal the latter —
  it refuses outright if the column it's asked about isn't actually classified
  `provider_identifier`, regardless of what the caller claims the tokens are.

Like `data.reidentify` post-migration, this never decrypts anything itself — it mints a
short-lived, single-use ticket (`app/core/phi_ticket.py`) the caller redeems directly against the
standalone resolver service on the HIVA Connect EC2 host. This orchestrator (Contabo, not
BAA-covered) only ever makes the classification decision; it never sees the resolved values.

Scoped to structured-dataset columns only (`StructuredDatasetColumn`, keyed by `dataset_id` +
`column_name`) — the concrete motivating case throughout this migration (Hivadox/Epic-Signal-style
uploaded reports). Live-connector `provider_identifier` columns (`phi_column_classifications`,
`app/core/phi_policy.py`) would need a parallel capability if that becomes a real need; not built
speculatively here.
"""

import time
import uuid
from typing import ClassVar

from pydantic import BaseModel, Field

from app.core.database import async_session
from app.core.phi_taxonomy import PhiClassification
from app.core.phi_ticket import MAX_TOKENS_PER_TICKET, mint_resolve_ticket
from app.fabric.adapters import resolve_internal_tenant_id
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn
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


class ResolveProviderNamesInput(BaseModel):
    dataset_id: str = Field(min_length=1)
    column_name: str = Field(min_length=1)
    tokens: list[str] = Field(
        min_length=1,
        max_length=MAX_TOKENS_PER_TICKET,
        description="phi_tok_... tokens from this column's stored rows.",
    )


class ResolveProviderNamesOutput(BaseModel):
    ticket: str = Field(description="Single-use, short-lived — redeem it directly against resolve_url.")
    resolve_url: str
    expires_in_seconds: int
    answer: str
    """Deterministic, code-authored — not LLM-narrated. `ticket`/`resolve_url` alone (no other
    field here reads as natural language) used to reach `capability_agent.py`'s generic
    `_summarize()` fallback, which had nothing but a JWT string and a URL to go on and guessed
    wrong: it told a user asking for a real name that the name "does not include the provider's
    name," reading as a second refusal even though the ticket had just been minted successfully.
    Every fact in this sentence (the mechanism, the expiry) is already 100% known at mint time —
    an LLM call adds guesswork, not information, so this is written directly rather than
    summarized. Same pattern `TabularConnector._answer()` already uses to skip that same
    generic-summarizer fallback for its own result."""


class ResolveProviderNamesCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.resolve_provider_names",
        version="0.1.0",
        title="Resolve provider/clinician identifier tokens for display",
        description=(
            "Resolves provider/clinician identifier tokens (e.g. a 'Provider Name'/'Clinician "
            "Name' column's phi_tok_... values) back to their real names. This is the correct "
            "capability whenever a user asks to see, name, or de-identify a specific clinician "
            "shown only as an opaque token — phrasing like 'who is this provider', 'can you give "
            "me their real name', 'name the actual providers, not just their IDs', or 'de-"
            "identify this clinician' all mean this capability, not a flat refusal: a de-"
            "identified token being shown does not mean the real name is unreachable, only that "
            "revealing it needs this authorized, audited path rather than the raw value. Refuses "
            "if the named column isn't actually classified provider_identifier — never usable for "
            "patient identifiers, which stay behind data.reidentify's human-approval gate instead. "
            "Does not decrypt or narrate anything itself: returns a ticket the caller redeems "
            "directly against the HIVA Connect resolver service, so the resolved name is never "
            "part of this capability's own output."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
            requires_phi_access=True,
        ),
        tags=["phi", "de-identification", "privacy", "reporting"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
        input_model=ResolveProviderNamesInput,
        output_model=ResolveProviderNamesOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ResolveProviderNamesInput.model_validate(request.payload)
        started = time.monotonic()

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        if internal_tenant_id is None:
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service.", tenant_id=ctx.tenant_id
            )
        tenant_uuid = uuid.UUID(internal_tenant_id)

        try:
            dataset_uuid = uuid.UUID(parsed.dataset_id)
        except ValueError:
            raise InvalidCapabilityInput(f"{parsed.dataset_id!r} is not a valid dataset id.")

        async with async_session() as session:
            dataset = await session.get(StructuredDataset, dataset_uuid)
            # Deliberately worded identically whether the dataset doesn't exist or belongs to
            # another tenant — same convention as structured_dataset_correction.py.
            if dataset is None or dataset.tenant_id != tenant_uuid:
                raise InvalidCapabilityInput(f"Dataset {parsed.dataset_id!r} does not exist.")

            column = await session.get(StructuredDatasetColumn, (dataset_uuid, parsed.column_name))
            if column is None:
                raise InvalidCapabilityInput(
                    f"Dataset {parsed.dataset_id!r} has no column named {parsed.column_name!r}."
                )

        if column.classification != PhiClassification.PROVIDER_IDENTIFIER.value:
            raise InvalidCapabilityInput(
                f"Column {parsed.column_name!r} is classified {column.classification!r}, not "
                "'provider_identifier'. This capability only ever resolves provider/clinician "
                "identifiers — it refuses every other classification, including "
                "direct_identifier, on purpose. Use data.reidentify (single token, human-approved) "
                "for any other case."
            )

        ticket = mint_resolve_ticket(tenant_uuid, parsed.tokens, purpose="resolve_provider_names")
        plural = "name" if len(parsed.tokens) == 1 else f"{len(parsed.tokens)} names"
        window_minutes = max(1, ticket.expires_in_seconds // 60)
        window_text = f"{window_minutes} minute" + ("" if window_minutes == 1 else "s")
        answer = (
            f"I've prepared an authorized request to reveal the real {plural} behind the token"
            f"{'' if len(parsed.tokens) == 1 else 's'} you asked about — I can't decrypt or "
            f"display it myself. Redeem the enclosed ticket within {window_text} to reveal it."
        )

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=ResolveProviderNamesOutput(
                ticket=ticket.ticket,
                resolve_url=ticket.resolve_url,
                expires_in_seconds=ticket.expires_in_seconds,
                answer=answer,
            ).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Reads this host's own database; no upstream.")


def build_capabilities() -> list[ResolveProviderNamesCapability]:
    return [ResolveProviderNamesCapability()]
