"""
Layer 4: LLM Ad Hoc Connection Disambiguation.

`_enforce_connection_disambiguation` is the actual safety mechanism this increment provides —
pure, deterministic, no I/O, no LLM. Every scenario below is provable to hold 100% of the time by
construction (that's what a unit test settles); the LLM's own judgment quality (picking the RIGHT
real connection when it isn't forced to ask) can only be sampled live, never proven here — see
scripts/e2e_verify_connection_disambiguation.py for that half of the rigor this was built with.

Also covers: the §0 `_declared_variables` prerequisite fix, the real-Postgres
`list_tenant_connections`/`get_connection_display_name` adapters (mirroring
test_credential_resolver.py's convention), and a defense-in-depth proof that the deep credential
check still refuses a wrong-tenant connection even through the NEW `with_connection_id` path this
increment adds.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest
from pydantic import BaseModel

from app.core.database import async_session
from app.fabric.adapters import get_connection_display_name, list_tenant_connections
from app.graph.nodes._capability_selection import (
    Selection,
    _build_catalogue,
    _declared_variables,
    _enforce_connection_disambiguation,
)
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver
from shared.fabric.composition import WorkflowDefinition, WorkflowRegistry, WorkflowStep
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry


class _In(BaseModel):
    value: str = ""


class _Out(BaseModel):
    ok: bool = True


def _descriptor(name: str, *, connector_types: list[str] | None = None) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        name=name, version="0.1.0", title=name, description="Test capability.",
        category="test", stability=Stability.STABLE,
        permissions=CapabilityPermissions(),
        input_model=_In, output_model=_Out,
        supported_connector_types=connector_types or [],
    )


class _FakeCapability:
    def __init__(self, name: str, *, connector_types: list[str] | None = None):
        self.descriptor = _descriptor(name, connector_types=connector_types)

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        return CapabilityResult(success=True, capability=self.descriptor.name, version=self.descriptor.version, output={})

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


def _connections(*names: str) -> list[dict]:
    return [{"connection_id": f"conn-{n}", "display_name": n} for n in names]


def _ctx(connection_id: str | None = None) -> CapabilityContext:
    return CapabilityContext(tenant_id="tenant-1", user_id="user-1", roles=["org_admin"], connection_id=connection_id)


class TestDeclaredVariablesWalksConnectionId:
    """§0's prerequisite fix — confirmed against a real research.compare_corpora-shaped fixture,
    since this exact gap was found live against the real registered workflow."""

    def test_var_referencing_connection_id_is_surfaced(self):
        definition = WorkflowDefinition(
            name="research.compare_corpora", version="0.1.0", title="t", description="d",
            steps=[
                WorkflowStep(
                    id="corpus_a", capability="research.query",
                    input={"question": "$var.question"}, connection_id="$var.connection_id_a",
                ),
                WorkflowStep(
                    id="corpus_b", capability="research.query",
                    input={"question": "$var.question"}, connection_id="$var.connection_id_b",
                ),
            ],
        )
        assert _declared_variables(definition) == ["connection_id_a", "connection_id_b", "question"]

    def test_literal_connection_id_is_not_a_variable(self):
        definition = WorkflowDefinition(
            name="t", version="0.1.0", title="t", description="d",
            steps=[WorkflowStep(id="s1", capability="a.cap", input={}, connection_id="conn-literal-123")],
        )
        assert _declared_variables(definition) == []

    def test_no_connection_id_is_unaffected(self):
        definition = WorkflowDefinition(
            name="t", version="0.1.0", title="t", description="d",
            steps=[WorkflowStep(id="s1", capability="a.cap", input={"x": "$var.claim_id"})],
        )
        assert _declared_variables(definition) == ["claim_id"]


class TestEnforceConnectionDisambiguationGoldenPath:
    def test_no_ambiguity_anywhere_is_a_byte_identical_noop(self):
        """The overwhelming common case (0 or 1 connections of every type touched, or every
        touched type already resolved by a hint) — literal object-identity snapshot, not merely
        an equality check, so a future change can't silently start reconstructing selections."""
        selection = Selection(kind="capability", name="research.query", payload={"question": "x"}, rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: (_ for _ in ()).throw(AssertionError("must not be called")),
            multi_connections_by_type={},
        )
        assert result is selection

    def test_none_kind_always_passes_through_even_with_real_ambiguity(self):
        selection = Selection(kind="none", direct_reply="hi", rationale="chat")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={},
            workflow_lookup=lambda name: (_ for _ in ()).throw(AssertionError("must not be called")),
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection


class TestEnforceConnectionDisambiguationCapability:
    def test_real_connection_id_passes_through_unchanged(self):
        candidates = _connections("Alpha", "Beta")
        selection = Selection(kind="capability", name="research.query", payload={}, connection_id="conn-Alpha", rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": candidates},
        )
        assert result is selection

    def test_missing_connection_id_asks_with_real_names(self):
        candidates = _connections("Alpha", "Beta")
        selection = Selection(kind="capability", name="research.query", payload={}, rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": candidates},
        )
        assert result.kind == "none"
        assert "connection disambiguation required" in result.rationale
        assert "Alpha" in result.direct_reply
        assert "Beta" in result.direct_reply
        assert result.connection_id is None

    def test_hallucinated_connection_id_is_never_trusted_asks_instead(self):
        """The core safety property: a real-shaped but WRONG id must not be treated as resolved
        just because it's non-None — the whole risk this increment closes is exactly this."""
        candidates = _connections("Alpha", "Beta")
        selection = Selection(kind="capability", name="research.query", payload={}, connection_id="not-a-real-id", rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": candidates},
        )
        assert result.kind == "none"

    def test_non_connector_backed_capability_is_never_asked(self):
        selection = Selection(kind="capability", name="claims.validate", payload={}, rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"claims.validate": _descriptor("claims.validate", connector_types=[])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection

    def test_unknown_hallucinated_capability_name_is_not_this_functions_problem(self):
        """A hallucinated capability name is caught for real downstream (HostCapabilityInvoker);
        this function has no descriptor to check against and must not crash."""
        selection = Selection(kind="capability", name="totally.made.up", payload={}, rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection


class TestEnforceConnectionDisambiguationPlan:
    def test_var_reference_resolved_in_payload_passes(self):
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d", read_only=True,
            steps=[WorkflowStep(id="s1", capability="research.query", input={"question": "x"}, connection_id="$var.connection_id_a")],
        )
        selection = Selection(
            kind="plan", payload={"connection_id_a": "conn-Alpha"},
            plan_definition=definition.model_dump(mode="json"), rationale="r",
        )
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection

    def test_unfilled_var_reference_asks(self):
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d", read_only=True,
            steps=[WorkflowStep(id="s1", capability="research.query", input={"question": "x"}, connection_id="$var.connection_id_a")],
        )
        selection = Selection(kind="plan", payload={}, plan_definition=definition.model_dump(mode="json"), rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result.kind == "none"

    def test_multi_step_plan_asks_on_the_first_ambiguous_step_even_if_a_later_one_is_fine(self):
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d", read_only=True,
            steps=[
                WorkflowStep(id="s1", capability="research.query", input={"question": "x"}, connection_id="$var.connection_id_a"),
                WorkflowStep(
                    id="s2", capability="research.query", input={"question": "y"},
                    connection_id="$var.connection_id_b", depends_on=[],
                ),
            ],
        )
        selection = Selection(
            kind="plan", payload={"connection_id_b": "conn-Alpha"},  # s1's var never filled
            plan_definition=definition.model_dump(mode="json"), rationale="r",
        )
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result.kind == "none"

    def test_for_each_step_item_placeholder_connection_id_is_rejected_not_left_to_chance(self):
        """A for_each fan-out cannot vary its connection per item (engine.py, out of scope) — an
        LLM attempting "$item" as a step's connection_id must be rejected, not silently accepted
        as some single arbitrary connection nobody actually chose."""
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d", read_only=True,
            steps=[
                WorkflowStep(
                    id="s1", capability="research.query", input={"question": "$item"},
                    for_each="$var.claim_ids", connection_id="$item",
                )
            ],
        )
        selection = Selection(
            kind="plan", payload={"claim_ids": ["a", "b"]},
            plan_definition=definition.model_dump(mode="json"), rationale="r",
        )
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result.kind == "none"

    def test_a_step_touching_an_ambiguous_type_with_no_connection_id_at_all_still_asks(self):
        """A step that never sets `connection_id` would otherwise silently fall back to the
        workflow run's own default connection — exactly the same silent-default risk as a bare
        `kind="capability"` selection leaving `connection_id` unset. Omission is not a safer
        signal than an explicit but wrong value; both must ask."""
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d", read_only=True,
            steps=[WorkflowStep(id="s1", capability="research.query", input={"question": "x"})],
        )
        selection = Selection(kind="plan", payload={}, plan_definition=definition.model_dump(mode="json"), rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result.kind == "none"

    def test_a_step_whose_capability_is_not_connector_backed_is_truly_unaffected(self):
        """The genuine no-op case: the step's capability doesn't touch any ambiguous type at all
        (e.g. reporting.render), regardless of whether it sets `connection_id`."""
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d", read_only=True,
            steps=[WorkflowStep(id="s1", capability="reporting.render", input={"format": "csv"})],
        )
        selection = Selection(kind="plan", payload={}, plan_definition=definition.model_dump(mode="json"), rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"reporting.render": _descriptor("reporting.render", connector_types=[])},
            workflow_lookup=lambda name: None,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection


class TestEnforceConnectionDisambiguationWorkflow:
    def _compare_corpora_like(self) -> WorkflowDefinition:
        return WorkflowDefinition(
            name="research.compare_corpora", version="0.1.0", title="t", description="d", read_only=True,
            steps=[
                WorkflowStep(id="a", capability="research.query", input={"question": "$var.question"}, connection_id="$var.connection_id_a"),
                WorkflowStep(id="b", capability="research.query", input={"question": "$var.question"}, connection_id="$var.connection_id_b"),
            ],
        )

    def test_both_vars_filled_passes(self):
        selection = Selection(
            kind="workflow", name="research.compare_corpora",
            payload={"question": "x", "connection_id_a": "conn-Alpha", "connection_id_b": "conn-Beta"}, rationale="r",
        )
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: self._compare_corpora_like(),
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection

    def test_one_var_unfilled_asks(self):
        selection = Selection(
            kind="workflow", name="research.compare_corpora",
            payload={"question": "x", "connection_id_a": "conn-Alpha"}, rationale="r",
        )
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={"research.query": _descriptor("research.query", connector_types=["documents"])},
            workflow_lookup=lambda name: self._compare_corpora_like(),
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result.kind == "none"

    def test_unresolvable_workflow_name_is_not_this_functions_problem(self):
        def _raise(name: str):
            raise LookupError("no such workflow")

        selection = Selection(kind="workflow", name="ghost.flow", payload={}, rationale="r")
        result = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name={},
            workflow_lookup=_raise,
            multi_connections_by_type={"documents": _connections("Alpha", "Beta")},
        )
        assert result is selection


@pytest.mark.asyncio
class TestBuildCatalogueConnectionHintPrecedence:
    """The precedence rule the design review caught: `connection_id_hint` (carried as
    `ctx.connection_id`, explicit and client-supplied — see `_capability_context.py`) must always
    win over LLM inference. A type it already resolves must be dropped from
    `multi_connections_by_type` entirely — never even shown to the LLM as ambiguous."""

    def _catalogue_setup(self, monkeypatch, candidates: list[dict]):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("research.query", connector_types=["documents"]))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())

        async def fake_list(tenant_id: str) -> dict[str, list[dict]]:
            return {"documents": candidates}
        monkeypatch.setattr("app.graph.nodes._capability_selection.list_tenant_connections", fake_list)

    async def test_hint_resolving_the_type_removes_it_from_ambiguity(self, monkeypatch):
        candidates = _connections("Alpha", "Beta")
        self._catalogue_setup(monkeypatch, candidates)

        _, _, multi, _ = await _build_catalogue(_ctx(connection_id="conn-Alpha"))
        assert multi == {}

    async def test_no_hint_leaves_the_type_ambiguous(self, monkeypatch):
        candidates = _connections("Alpha", "Beta")
        self._catalogue_setup(monkeypatch, candidates)

        _, _, multi, _ = await _build_catalogue(_ctx(connection_id=None))
        assert multi == {"documents": candidates}

    async def test_hint_not_matching_any_real_connection_leaves_the_type_ambiguous(self, monkeypatch):
        """A stale/wrong hint must not silently suppress a real ambiguity."""
        candidates = _connections("Alpha", "Beta")
        self._catalogue_setup(monkeypatch, candidates)

        _, _, multi, _ = await _build_catalogue(_ctx(connection_id="conn-not-real"))
        assert multi == {"documents": candidates}

    async def test_single_connection_of_a_type_is_never_ambiguous(self, monkeypatch):
        self._catalogue_setup(monkeypatch, _connections("OnlyOne"))

        _, _, multi, _ = await _build_catalogue(_ctx())
        assert multi == {}


def _external_org_id() -> str:
    return f"org-{uuid.uuid4()}"


@pytest.fixture
async def tenant() -> tuple[str, str]:
    """Returns (external_org_id, internal_tenant_id) — `list_tenant_connections`/
    `_build_catalogue` take the EXTERNAL org id (what `CapabilityContext.tenant_id` carries);
    `ConnectionRepository` takes the INTERNAL uuid. Mirrors test_credential_resolver.py's own
    `tenant_id` fixture, split into both forms since this file needs both."""
    external_org_id = _external_org_id()
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(external_org_id)
        await session.commit()
        return external_org_id, str(tenant.tenant_id)


async def _create_connection(
    internal_tenant_id: str, *, connector_type: str = "documents", display_name: str = "test connection",
    is_default: bool = False,
) -> str:
    async with async_session() as session:
        connection = await ConnectionRepository(session).create(
            uuid.UUID(internal_tenant_id), connector_type, display_name, is_default=is_default,
        )
        await session.commit()
        return str(connection.connection_id)


class TestListTenantConnections:
    async def test_groups_by_connector_type(self, tenant):
        external_org_id, internal_tenant_id = tenant
        await _create_connection(internal_tenant_id, connector_type="documents", display_name="Corpus A")
        await _create_connection(internal_tenant_id, connector_type="documents", display_name="Corpus B")
        await _create_connection(internal_tenant_id, connector_type="fhir", display_name="EHR")

        grouped = await list_tenant_connections(external_org_id)

        assert {c["display_name"] for c in grouped["documents"]} == {"Corpus A", "Corpus B"}
        assert {c["display_name"] for c in grouped["fhir"]} == {"EHR"}

    async def test_unknown_tenant_returns_empty_dict_not_an_error(self):
        assert await list_tenant_connections(_external_org_id()) == {}

    async def test_cross_tenant_isolation(self, tenant):
        external_org_id, internal_tenant_id = tenant
        await _create_connection(internal_tenant_id, connector_type="documents", display_name="Mine")

        other_external = _external_org_id()
        async with async_session() as session:
            other_tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(other_external)
            await session.commit()
        await _create_connection(str(other_tenant.tenant_id), connector_type="documents", display_name="NotMine")

        grouped = await list_tenant_connections(external_org_id)
        names = {c["display_name"] for c in grouped["documents"]}
        assert names == {"Mine"}


class TestGetConnectionDisplayName:
    async def test_resolves_a_real_connection(self, tenant):
        _, internal_tenant_id = tenant
        conn_id = await _create_connection(internal_tenant_id, display_name="My Connection")
        assert await get_connection_display_name(conn_id) == "My Connection"

    async def test_returns_none_for_an_unknown_id(self):
        assert await get_connection_display_name(str(uuid.uuid4())) is None

    async def test_returns_none_for_a_malformed_id(self):
        assert await get_connection_display_name("not-a-uuid") is None


class TestDefenseInDepthBypassingTheGuardrail:
    """Even if `_enforce_connection_disambiguation` were skipped or buggy, the deep check the
    whole risk model relies on (`ConnectionCredentialResolver.resolve`) still refuses a
    wrong-tenant connection id — proving the deep check is real for the EXACT new composition
    Layer 4 introduces (`CapabilityContext.with_connection_id()` -> `ctx.connection_id` ->
    `resolve()`), not merely assumed by analogy to the Multi-Connection Querying foundation's own
    (already-covered) direct resolver tests."""

    async def test_with_connection_id_still_rejects_another_tenants_connection(self, tenant):
        _, internal_tenant_id = tenant
        other_external = _external_org_id()
        async with async_session() as session:
            other_tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(other_external)
            await session.commit()
        other_conn_id = await _create_connection(str(other_tenant.tenant_id), connector_type="documents")

        ctx = CapabilityContext(tenant_id=internal_tenant_id).with_connection_id(other_conn_id)
        resolver = ConnectionCredentialResolver(connector_type="documents")

        with pytest.raises(RuntimeError, match="No 'documents' connection"):
            await resolver.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
