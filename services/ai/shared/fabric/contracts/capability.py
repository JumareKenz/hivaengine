"""
The Standard Capability Interface — the one contract every HIVA capability implements.

The whole point: Claimify, Reporting, Research, NL2SQL, OCR, Forecasting and anything built later
are invoked *identically*. A host that can run one can run all of them, and adding a capability is
writing a class, never editing the core.

Two design choices carry most of the weight here:

1. **The descriptor owns the input/output models, not just their JSON Schema.** Holding the actual
   Pydantic classes (excluded from serialization) means the *host* validates payloads before
   `execute()` is ever called. A capability therefore cannot skip validating its own input, and the
   JSON Schema published to the SDK/docs is derived from the same class that validates at runtime —
   they cannot drift, because there is only one definition.

2. **Audit and permissions are declared here but enforced elsewhere.** `permissions` is data; the
   host reads it and enforces it against shared.auth. `execute()` receives an already-authorized
   context. A capability that forgets to check permissions is therefore still safe, which is the
   opposite of the usual arrangement where every handler re-implements its own check.

Note what is absent: no `tenant_id` parameter, no database handle, no HTTP client. Those arrive via
`CapabilityContext` and the capability's own constructor (dependency injection), keeping the
contract free of any assumption about where a capability's data actually lives.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, computed_field

from shared.fabric.contracts.context import CapabilityContext
from shared.fabric.contracts.errors import ErrorInfo

SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"
"""Plain major.minor.patch. Pre-release/build metadata is deliberately unsupported: it would pull in
a semver dependency and invite `1.0.0-rc.1` versions in a registry whose ordering rules would then
need to be explained to every capability author. If that need ever becomes real, widen this pattern
and `Version.sort_key` together."""


class Stability(str, Enum):
    """How much a caller may rely on this contract holding still."""

    EXPERIMENTAL = "experimental"  # may change or vanish without a major bump
    BETA = "beta"  # contract stable, implementation still hardening
    STABLE = "stable"  # additive changes only within this major version
    DEPRECATED = "deprecated"  # still served, scheduled for removal


class HealthStatus(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"  # serving, but an upstream or dependency is impaired
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"  # health could not be determined (never assume healthy)


class CapabilityDomain(str, Enum):
    """The platform's top-level, buying-center-aligned taxonomy — a small, closed list, unlike
    `category` below. A catalogue only stays browsable if its top-level nav is stable; growing it
    is a deliberate product decision (add a member here, bump this module's contract version),
    not something every new capability author should be free to invent per-registration the way
    `category`/`tags` are. Every capability the platform actually serves should declare one; this
    field stays `Optional` at the type level only so host-plumbing test fixtures that build a
    throwaway descriptor (see `category="test"` fixtures) aren't forced to care about marketplace
    taxonomy — the real catalogue's completeness is enforced by
    `orchestrator/tests/test_capability_taxonomy.py`, not by a required-field constraint here.
    """

    CLINICAL_INTELLIGENCE = "clinical_intelligence"
    """Content-bearing clinical reasoning: terminology, clinical NLP, clinical rules, DRG/case-mix
    grouping. hiva-cdi's real terminology (ICD-10-CM/PCS, LOINC) and clinical NLP (OpenMed +
    medspacy ConText) capabilities live here; DRG/case-mix grouping remains protocol-only
    (confirmed dead end this session — no rule-content license, and real claims data has no
    diagnosis/procedure/POA fields to feed a grouper even if one existed)."""

    REVENUE_INTELLIGENCE = "revenue_intelligence"
    """Claims validation/vetting and everything that composes over it toward the buying-center
    Revenue Integrity story: fraud/anomaly detection, quality scoring, financial impact, and the
    revenue_integrity.* composite itself."""

    KNOWLEDGE_INTELLIGENCE = "knowledge_intelligence"
    """RAG/document-grounded question answering and the corpus it answers against."""

    DATA_INTELLIGENCE = "data_intelligence"
    """NL2SQL / universal query and schema introspection over connected structured sources."""

    REPORTING_ANALYTICS = "reporting_analytics"
    """Turning structured data into delivered documents (PDF/PPTX/CSV today). Not one of the
    example categories in the taxonomy request this enum was built from — added because no other
    member fits without stretching it (Document Intelligence, in and out of this codebase and the
    industry generally, means extracting structured data *from* documents, the opposite
    direction) and PHASE2.md already names this group "Reporting & Analytics" (§7)."""

    AUTOMATION = "automation"
    """Workflow/action orchestration capabilities. No members yet — reserved for e.g. a future
    report-scheduling or approval-workflow capability."""

    COMMUNICATION = "communication"
    """Outbound delivery: email, webhook notification, etc. No members yet — report delivery is
    explicitly out of scope for reporting.render today (ADR-005; PHASE2.md §7) and would land
    here when built."""

    DOCUMENT_INTELLIGENCE = "document_intelligence"
    """Extracting structured understanding *from* documents (OCR, form/table extraction, document
    classification) — the mirror image of Reporting & Analytics. No members yet: nothing in this
    codebase does document understanding today."""

    SECURITY = "security"
    """Identity, credential, and access-control capabilities. No members yet — auth today is
    platform infrastructure (shared.auth), not something exposed through the capability fabric."""

    INFRASTRUCTURE = "infrastructure"
    """Platform-operational capabilities (health/observability surfaces exposed as a capability
    rather than a side-channel route). No members yet."""

    COLLABORATIVE_INTELLIGENCE = "collaborative_intelligence"
    """Cross-domain synthesis where multiple domain specialists reason independently over the same
    case and their findings are reconciled into one recommendation — distinct from a single
    generalist capability_agent selecting tools, and distinct from `executive.*`'s deterministic
    (non-LLM) merge of two capability outputs. First members: `collaboration.*`
    (clinical_specialist_opinion, revenue_specialist_opinion, synthesize_opinions)."""

    COMPLIANCE_INTELLIGENCE = "compliance_intelligence"
    """Reporting and oversight over the platform's own operational history — who accessed what,
    and whether that record has been tampered with. Distinct from `SECURITY` (identity/credential/
    access-control enforcement, still unbuilt): this is read-only reporting on an already-enforced,
    already-append-only audit trail, not the enforcement itself. First members: `compliance.*`
    (access_report, verify_audit_integrity)."""


class MarketplaceTier(str, Enum):
    """Packaging tier. Descriptive only, like `cost_estimate_usd` below and
    `permissions.requires_gpu` — there is no billing or entitlement system anywhere in this
    platform that reads this field yet. Exists so the metadata shape is ready before external
    developers start registering capabilities, per the same reasoning that motivated
    `requires_gpu`."""

    FOUNDATION = "foundation"  # bundled with the base platform — every capability today is this
    PREMIUM = "premium"  # a paid add-on, once a billing/entitlement system exists
    ENTERPRISE = "enterprise"  # custom/contracted, once a billing/entitlement system exists


class CapabilityPermissions(BaseModel):
    """Declarative authorization requirements. Read and enforced by the host."""

    model_config = ConfigDict(frozen=True)

    required_roles: list[str] = Field(default_factory=list)
    """Caller needs at least ONE of these (checked through shared.auth's RoleHierarchy, so a
    higher role satisfies a lower requirement). Empty => any authenticated tenant member."""

    requires_approval: bool = False
    """Route through the host's governance gate and wait for a human before executing. The
    orchestrator satisfies this with its existing LangGraph `interrupt()` pause."""

    mutating: bool = False
    """Changes state somewhere — in HIVA's data, or in the outside world (sending an email counts).
    Kept separate from `requires_approval` because some mutations are auto-approvable, and because
    read-only capabilities can be safely retried while mutating ones cannot."""

    scopes: list[str] = Field(default_factory=list)
    """Optional fine-grained scopes for OAuth2/OIDC-issued tokens, checked in addition to roles."""

    timeout_seconds: float | None = None
    """Enforced, not documentation: the host wraps `execute()` in `asyncio.wait_for` when set
    (see `CapabilityHost.invoke`) and raises a typed `CapabilityTimeout` on expiry. `None` means
    no ceiling — safe as a default only because most capabilities today are short, interactive
    query/action calls; a long-running one should set this explicitly rather than rely on the
    absence of a limit."""

    requires_phi_access: bool = False
    """Declares that this capability touches PHI. Descriptive only in this version — there is no
    PHI-clearance role anywhere in shared.auth to enforce against yet, and inventing one as a side
    effect of this field would be exactly the kind of unreviewed authorization decision this
    platform's ADRs exist to avoid making implicitly. See docs/platform/adr/ADR-011 (the
    de-identification choke point that made this field's first real users); enforcement here still
    continues to rely on `required_roles`/`scopes`, not this field."""

    long_running: bool = False
    """A scheduling/UI hint (e.g. "don't show a spinner expecting sub-second completion"), not an
    exemption from `timeout_seconds` — the two are independent. A capability that is genuinely
    long-running should still set an explicit, generous `timeout_seconds` rather than rely on the
    default of no limit."""

    requires_gpu: bool = False
    """Declarative only — there is no GPU scheduler anywhere in this platform. Exists so a future
    scheduler (or today's human operator reading the catalogue) has something to key off of."""


class CapabilityDescriptor(BaseModel):
    """Everything knowable about a capability without executing it: metadata, version, permissions,
    and its input/output contract. This is what `GET /api/v2/capabilities` serves, what the SDK
    generates against, and what the docs are built from."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
    """Dotted lowercase, e.g. `data.query`, `claimify.vet_claim`. The dots are a namespace
    convention for humans and catalog grouping — the registry treats the name as one opaque key."""

    version: str = Field(pattern=SEMVER_PATTERN)
    title: str
    description: str
    category: str = Field(min_length=1)
    """Free-form (`data`, `verification`, `reporting`, `forecasting`, ...) rather than an enum:
    constraining it would mean editing the core to introduce a new kind of capability, which is
    precisely what this platform is built to avoid."""

    stability: Stability = Stability.EXPERIMENTAL
    permissions: CapabilityPermissions = Field(default_factory=CapabilityPermissions)
    tags: list[str] = Field(default_factory=list)
    owner: str | None = None  # team/service accountable for it

    domain: CapabilityDomain | None = None
    """The top-level marketplace taxonomy this capability belongs to. See `CapabilityDomain` for
    why this is a separate, closed field from the free-form `category` above: `category` is a
    per-author namespace tag (today: data/research/claims/knowledge/reporting/revenue_integrity/
    verification), `domain` is the small stable list a catalogue's top-level nav is built from.
    `None` is only ever correct for host-plumbing test fixtures — every capability actually
    served by a host should set this."""

    tier: MarketplaceTier = MarketplaceTier.FOUNDATION
    license: str = "HIVA-Proprietary"
    """Distribution license for this capability package. Every capability in this repository
    today shares one license; a third-party capability package would declare its own."""

    supported_regions: list[str] = Field(default_factory=list)
    """ISO-ish region/jurisdiction codes this capability is valid or was built for (e.g. `"US"`
    for something that encodes CMS/HIPAA-specific logic). Descriptive only — no region gate
    exists anywhere in this platform. Empty means "not region-restricted," not "supports
    nothing" (same convention as `supported_connector_types` below) — true of every capability
    today, since none of them hard-code a national coding system."""

    supported_healthcare_domains: list[str] = Field(default_factory=list)
    """Free-form healthcare business-function tags for marketplace filtering (e.g.
    `"revenue_cycle_management"`, `"prior_authorization"`, `"population_health"`) — finer-grained
    than `domain` and orthogonal to the generic `tags` field, which is not healthcare-specific."""

    documentation: str | None = None
    """Repo-relative pointer to this capability's written documentation (today: a PHASE2.md
    section, since no per-capability README or hosted docs site exists yet). Not a URL — no
    published docs site exists to make one resolvable."""

    deprecated_since: str | None = Field(default=None, pattern=SEMVER_PATTERN)
    replaced_by: str | None = None  # capability name to migrate to

    dependencies: list[str] = Field(default_factory=list)
    """Other capability *names* this one calls internally (unversioned — a dependency resolves
    through the same "highest stable" policy any unversioned caller gets). Validated for
    existence and cycles across the whole registered graph by
    `CapabilityRegistry.validate_dependencies()`, run once after registration completes.

    Deliberately NOT auto-injected into `execute()`: no capability declares one yet, so guessing
    a calling convention now would be speculative. A capability that wants to call a declared
    dependency does so through the same `CapabilityHost.invoke()` a top-level caller would use —
    it gets the same authorization/audit/event guarantees, not a bypass. See ADR-006.
    """

    supported_connector_types: list[str] = Field(default_factory=list)
    """Which `Connector.connector_type`s this capability can act against. Auto-populated for
    connector-backed capabilities (`ConnectorCapability.__init__`) from the wrapped connector's
    own type. Empty means "not connector-scoped" (e.g. Claimify has no `connection_id` concept at
    all) — never interpreted as "supports nothing." Enforced in
    `ConnectorCapability._connector_context()` against the caller's actual `connection_id`, not
    here: the descriptor only declares the constraint, matching every other permission field."""

    cost_estimate_usd: float | None = None
    """Approximate cost per invocation. Descriptive only — no billing integration reads this yet."""

    estimated_latency_ms: int | None = None
    """A typical-case baseline for catalogue/UI display. Descriptive only — not compared against
    real `execution_ms` today, though `CapabilityResult.execution_ms` is what a future comparison
    would use."""

    input_model: type[BaseModel] = Field(exclude=True)
    output_model: type[BaseModel] = Field(exclude=True)
    """Excluded from serialization because a class isn't JSON. Their schemas are published via the
    computed fields below; the classes themselves stay in-process for host-side validation."""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def input_schema(self) -> dict[str, Any]:
        return self.input_model.model_json_schema()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def output_schema(self) -> dict[str, Any]:
        return self.output_model.model_json_schema()

    @property
    def qualified_name(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def sort_key(self) -> tuple[int, int, int]:
        major, minor, patch = self.version.split(".")
        return int(major), int(minor), int(patch)


class CapabilityRequest(BaseModel):
    """A payload plus its handling options. The payload stays an untyped dict at this boundary —
    it is validated into the descriptor's `input_model` by the host, which is the only component
    that knows both the request and which capability it is bound for."""

    payload: dict[str, Any] = Field(default_factory=dict)

    idempotency_key: str | None = None
    """Caller-supplied. For mutating capabilities a host may use it to collapse retries; read-only
    capabilities ignore it."""

    options: dict[str, Any] = Field(default_factory=dict)
    """Execution hints (timeouts, verbosity, "skip the LLM step"). Capability-specific and
    optional by construction — a capability must behave correctly when this is empty."""


class CapabilityResult(BaseModel):
    """The uniform outcome shape. Note `success` is explicit rather than inferred from `error` being
    None: a capability can legitimately succeed while reporting warnings, and conflating the two
    made every caller write the same defensive check."""

    success: bool
    capability: str
    version: str

    output: dict[str, Any] | None = None
    error: ErrorInfo | None = None
    warnings: list[str] = Field(default_factory=list)

    execution_ms: int | None = None
    correlation_id: str | None = None

    approval_id: str | None = None
    """Set when execution paused at a governance gate instead of completing. `success` is False and
    `error.code` is `approval_required` in that case — the invocation is not finished, and the
    caller resumes it through the host's approval endpoint."""


class CapabilityHealth(BaseModel):
    status: HealthStatus = HealthStatus.UNKNOWN
    detail: str | None = None
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    upstream: dict[str, str] = Field(default_factory=dict)
    """Per-dependency status, e.g. {"admin_chat": "healthy", "postgres": "degraded"} — so
    /health/diagnostics can say *what* is broken, not merely that something is."""


@runtime_checkable
class Capability(Protocol):
    """Implement this and register it; nothing in the platform core changes.

    A Protocol rather than an ABC so a capability need not inherit from a platform class —
    it keeps capability packages free of a hard import dependency on this module at runtime, and
    lets existing objects (the orchestrator's Connectors, via an adapter) satisfy the interface
    without modification. `runtime_checkable` supports the registry's structural validation at
    registration time, which is where a malformed capability should be caught.
    """

    descriptor: ClassVar[CapabilityDescriptor]

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        """Run it. The host has already: verified the caller, enforced `permissions`, validated
        `request.payload` against `descriptor.input_model`, and bound the ambient context.

        Raise a `CapabilityError` subclass for typed failures; anything else is caught by the host
        and reported as `execution_failed` rather than escaping to the transport layer."""
        ...

    async def health(self) -> CapabilityHealth:
        """Cheap liveness/readiness probe for this capability specifically. Must not require a
        tenant context — it answers "could this serve anyone right now", not "can it serve you"."""
        ...
