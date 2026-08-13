"""
`select_capability_or_workflow` — the catalogue filter (only requires_approval=False capabilities
and read_only=True workflows are ever offered, and workflows are additionally role-filtered) and
the JSON-in-prompt selection/parsing/fallback convention, matching `planner.py`'s own established
discipline (see tests/test_planner_fallback.py).
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import json
from typing import ClassVar

import pytest
from pydantic import BaseModel

from app.core.graph_state import UserContext
from app.graph.nodes._capability_context import capability_context_from_state
from app.graph.nodes._capability_selection import (
    _MAX_PLAN_STEPS,
    Selection,
    _build_catalogue,
    _build_plan_selection,
    _correct_false_memory_claim,
    _declared_variables,
    _workflow_is_visible,
    select_capability_or_workflow,
)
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


class _FakeInput(BaseModel):
    value: str = ""


class _FakeOutput(BaseModel):
    """Declares the fields these tests' plan fixtures actually read.

    `anomalies` is not decoration: plan-time validation now checks every `$steps.<id>.<field>`
    reference against the producing capability's declared output model, so a fixture whose model
    omits a field its own plan reads is indistinguishable from the real defect that check exists to
    catch (a model guessing `$steps.q.rows` from a capability that returns `data`). The real
    `claims.anomaly` does return `anomalies`, so declaring it here keeps the fixture faithful
    rather than merely quiet."""

    ok: bool = True
    anomalies: list[dict] = []


class _FakeCapability:
    def __init__(self, name: str, *, requires_approval: bool = False, mutating: bool = False, required_roles=None):
        self.descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
            name=name, version="0.1.0", title=name, description=f"Test capability {name}.",
            category="test", stability=Stability.STABLE,
            permissions=CapabilityPermissions(
                requires_approval=requires_approval, mutating=mutating, required_roles=required_roles or [],
            ),
            input_model=_FakeInput, output_model=_FakeOutput,
        )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        return CapabilityResult(success=True, capability=self.descriptor.name, version=self.descriptor.version, output={})

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


def _flow(name: str, *, read_only: bool = True, required_permissions=None) -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name, version="0.1.0", title=name, description=f"Test workflow {name}.",
        read_only=read_only, required_permissions=required_permissions or [],
        steps=[WorkflowStep(id="s1", capability="a.cap", input={"value": "$var.claim_id"})],
    )


def _ctx(roles=None) -> CapabilityContext:
    return CapabilityContext(tenant_id="tenant-1", user_id="user-1", roles=roles or ["org_admin"])


class _FakeRouter:
    def __init__(self, response: dict | str) -> None:
        self._response = response
        self.messages: list[dict] = []

    async def chat(self, messages, task, temperature=0.0):
        self.messages = messages
        return self._response if isinstance(self._response, str) else json.dumps(self._response)

    async def chat_with_usage(self, messages, task, temperature=0.0):
        from shared.llm.client import LLMResponse, LLMUsage

        content = await self.chat(messages, task, temperature)
        return LLMResponse(
            content=content,
            usage=LLMUsage(provider="fake", model="fake", prompt_tokens=1, completion_tokens=1, total_tokens=2, latency_ms=1),
        )


class TestCatalogueFilter:
    async def test_requires_approval_capability_is_excluded(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("safe.cap"))
        registry.register(_FakeCapability("gated.cap", requires_approval=True))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())

        capabilities, _, _, _ = await _build_catalogue(_ctx())
        assert {c.name for c in capabilities} == {"safe.cap"}

    async def test_mutating_capability_is_excluded(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("safe.cap"))
        registry.register(_FakeCapability("mutating.cap", mutating=True))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())

        capabilities, _, _, _ = await _build_catalogue(_ctx())
        assert {c.name for c in capabilities} == {"safe.cap"}

    async def test_non_read_only_workflow_is_excluded(self, monkeypatch):
        capability_registry = CapabilityRegistry()
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: capability_registry)
        workflow_registry = WorkflowRegistry()
        workflow_registry.register(_flow("read_only.flow", read_only=True))
        workflow_registry.register(_flow("mutating.flow", read_only=False))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: workflow_registry)

        _, workflows, _, _ = await _build_catalogue(_ctx())
        assert {w.name for w in workflows} == {"read_only.flow"}

    def test_role_filtered_workflow_visibility(self):
        visible = _flow("visible.flow", required_permissions=["org_admin"])
        hidden = _flow("hidden.flow", required_permissions=["org_admin"])
        assert _workflow_is_visible(visible, ["org_admin"]) is True
        assert _workflow_is_visible(hidden, ["org_viewer"]) is False
        # org_admin inherits org_viewer via ORG_ROLE_HIERARCHY, but not the reverse.
        no_requirement = _flow("open.flow", required_permissions=[])
        assert _workflow_is_visible(no_requirement, []) is True


class TestDeclaredVariables:
    def test_walks_nested_input_for_var_placeholders(self):
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                WorkflowStep(id="s1", capability="a.cap", input={"claim_id": "$var.claim_id"}),
                WorkflowStep(
                    id="s2", capability="b.cap",
                    input={"rows": [{"nested": {"deep": "$var.question"}}]},
                    depends_on=[],
                ),
            ],
        )
        assert _declared_variables(definition) == ["claim_id", "question"]


@pytest.mark.asyncio
class TestSelectCapabilityOrWorkflow:
    async def test_prompt_requires_an_honest_rationale_not_a_false_memory_claim(self, monkeypatch):
        """Real bug found live (2026-08-09): on a genuinely fresh conversation (zero prior turns,
        so the "Recent turns..." system message this test's own sibling
        `test_recent_turns_absent_leaves_prompt_at_two_messages` confirms is OMITTED entirely when
        empty), the LLM answered a question about the tenant's own dataset from general background
        knowledge, then claimed in `rationale` that the answer was "already known from prior
        conversation memory" — a claim with no textual basis anywhere in what it actually received
        this turn. Nothing in the prompt asked for an accurate rationale or warned against this
        specific false claim; this proves the fix ships. Live LLM compliance was verified
        separately, the same way every other prompt-driven fix this session was — this test only
        proves the instruction is actually in the prompt the model sees."""
        registry = CapabilityRegistry()
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "y"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("what does this metric measure?", _ctx())

        system_prompt = fake.messages[0]["content"]
        assert "never claim something was recalled from prior conversation turns" in system_prompt
        assert "general/background knowledge" in system_prompt

    async def test_false_memory_claim_is_corrected_when_no_context_was_actually_given(self, monkeypatch):
        """The deterministic backstop for the same bug — the prompt instruction alone did NOT
        change the model's behavior at temperature=0.0 (three live retries against production
        produced the byte-identical false claim every time), so this must not depend on LLM
        compliance at all. `recent_turns`/`recalled_context` are both omitted here, exactly the
        live-reproduced scenario — the code can prove the rationale's claim false with certainty."""
        registry = CapabilityRegistry()
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({
            "kind": "none", "name": None, "payload": {},
            "rationale": "The user asks for a definition of the metric, which is already known "
                         "from prior conversation memory. No data query or capability is needed.",
            "direct_reply": "It measures X.",
        })
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("what does this metric measure?", _ctx())

        assert "prior conversation" not in selection.rationale.lower()
        assert "general/background knowledge" in selection.rationale
        assert selection.direct_reply == "It measures X."  # the actual answer text is untouched

    async def test_memory_claim_is_left_alone_when_recent_turns_were_genuinely_provided(self, monkeypatch):
        """The correction must be conditional, not unconditional censorship of the phrase — when
        recent_turns really was provided this call, a rationale referencing it is not false."""
        registry = CapabilityRegistry()
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({
            "kind": "none", "name": None, "payload": {},
            "rationale": "Resolved from earlier in this conversation, where the metric was named.",
            "direct_reply": "It measures X.",
        })
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow(
            "what does that measure?", _ctx(), recent_turns=[{"role": "user", "text": "tell me about metric X"}],
        )

        assert "earlier in this conversation" in selection.rationale

    async def test_unrelated_rationale_is_never_touched(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({
            "kind": "capability", "name": "a.cap", "payload": {"value": "x"},
            "rationale": "This directly matches the capability's stated purpose.", "direct_reply": None,
        })
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("do the thing", _ctx())

        assert selection.rationale == "This directly matches the capability's stated purpose."

    async def test_happy_path_capability_selection(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "capability", "name": "a.cap", "payload": {"value": "x"}, "rationale": "fits", "direct_reply": None})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("do the thing", _ctx())
        assert selection.model_dump(exclude={"llm_usage"}) == Selection(
            kind="capability", name="a.cap", payload={"value": "x"}, rationale="fits", direct_reply=None
        ).model_dump(exclude={"llm_usage"})
        assert selection.llm_usage is not None  # a real successful call always populates it

    async def test_happy_path_workflow_selection(self, monkeypatch):
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: CapabilityRegistry())
        workflow_registry = WorkflowRegistry()
        workflow_registry.register(_flow("a.flow"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: workflow_registry)
        fake = _FakeRouter({"kind": "workflow", "name": "a.flow", "payload": {"claim_id": "C1"}, "rationale": "fits", "direct_reply": None})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("run the workflow", _ctx())
        assert selection.kind == "workflow"
        assert selection.name == "a.flow"

    async def test_none_with_a_real_reply(self, monkeypatch):
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: CapabilityRegistry())
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "just chatting", "direct_reply": "Hi there!"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("hello", _ctx())
        assert selection.kind == "none"
        assert selection.direct_reply == "Hi there!"

    async def test_malformed_json_degrades_to_none_with_no_reply(self, monkeypatch):
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: CapabilityRegistry())
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter("not json at all")
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("do something", _ctx())
        assert selection.kind == "none"
        assert selection.direct_reply is None  # the "selection call itself failed" signal

    async def test_llm_exception_degrades_to_none_with_no_reply(self, monkeypatch):
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: CapabilityRegistry())
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())

        class _RaisingRouter:
            async def chat_with_usage(self, *args, **kwargs):
                raise RuntimeError("provider down")

        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _RaisingRouter())

        selection = await select_capability_or_workflow("do something", _ctx())
        assert selection.kind == "none"
        assert selection.direct_reply is None


class TestBuildPlanSelection:
    """`_build_plan_selection` — turning the LLM's raw `steps` JSON into a validated, ephemeral
    `WorkflowDefinition`, reusing the Composition Engine's own validators (WorkflowStep/
    WorkflowDefinition/WorkflowGraph) rather than a second hand-rolled one."""

    def _capabilities(self):
        return [
            _FakeCapability("claims.anomaly", required_roles=["org_admin"]).descriptor,
            _FakeCapability("reporting.render", required_roles=["org_viewer"]).descriptor,
        ]

    def test_happy_path_two_step_chain(self):
        parsed = {
            "kind": "plan",
            "steps": [
                {"id": "detect", "capability": "claims.anomaly", "input": {"claim_id": "$var.claim_id"}, "depends_on": []},
                {
                    "id": "report", "capability": "reporting.render",
                    "input": {"title": "Anomalies", "data": "$steps.detect.anomalies", "format": "csv"},
                    "depends_on": ["detect"],
                },
            ],
            "payload": {"claim_id": "C1"},
            "rationale": "chain anomaly detection into a report",
        }

        selection = _build_plan_selection(parsed, self._capabilities())

        assert selection.kind == "plan"
        assert selection.direct_reply is None
        assert selection.payload == {"claim_id": "C1"}
        definition = selection.plan_definition
        assert definition["read_only"] is True
        assert sorted(definition["required_permissions"]) == ["org_admin", "org_viewer"]
        assert [s["id"] for s in definition["steps"]] == ["detect", "report"]
        assert sorted(definition["expected_outputs"]) == ["detect", "report"]  # every step, not a subset

    def test_capability_outside_catalogue_is_not_rejected_here(self):
        """A hallucinated/unknown capability name is still a structurally valid WorkflowStep —
        real resolution/authorization is Planner.plan()'s job at execution time, not this
        (advisory, no-I/O) construction step."""
        parsed = {
            "kind": "plan",
            "steps": [{"id": "s1", "capability": "unknown.cap", "input": {}, "depends_on": []}],
            "payload": {},
        }
        selection = _build_plan_selection(parsed, capabilities=[])
        assert selection.kind == "plan"
        assert selection.plan_definition["required_permissions"] == []

    def test_bad_step_id_pattern_raises(self):
        parsed = {"kind": "plan", "steps": [{"id": "Bad-ID!", "capability": "claims.anomaly", "input": {}, "depends_on": []}]}
        with pytest.raises(Exception):  # pydantic ValidationError
            _build_plan_selection(parsed, self._capabilities())

    def test_cycle_raises_invalid_workflow_graph(self):
        parsed = {
            "kind": "plan",
            "steps": [
                {"id": "a", "capability": "claims.anomaly", "input": {"x": "$steps.b"}, "depends_on": ["b"]},
                {"id": "b", "capability": "claims.anomaly", "input": {"x": "$steps.a"}, "depends_on": ["a"]},
            ],
        }
        with pytest.raises(Exception):  # InvalidWorkflowGraph
            _build_plan_selection(parsed, self._capabilities())

    def test_undeclared_steps_reference_raises(self):
        parsed = {
            "kind": "plan",
            "steps": [
                {"id": "s1", "capability": "claims.anomaly", "input": {"x": "$steps.s2.field"}, "depends_on": []},
                {"id": "s2", "capability": "claims.anomaly", "input": {}, "depends_on": []},
            ],
        }
        with pytest.raises(Exception):  # InvalidWorkflowGraph: undeclared dependency
            _build_plan_selection(parsed, self._capabilities())

    def test_too_many_steps_raises(self):
        steps = [
            {"id": f"s{i}", "capability": "claims.anomaly", "input": {}, "depends_on": []}
            for i in range(_MAX_PLAN_STEPS + 1)
        ]
        with pytest.raises(Exception):
            _build_plan_selection({"kind": "plan", "steps": steps}, self._capabilities())

    def test_empty_steps_raises(self):
        with pytest.raises(Exception):
            _build_plan_selection({"kind": "plan", "steps": []}, self._capabilities())

    def test_for_each_step_builds_and_survives_onto_the_plan_definition(self):
        """The ad hoc composer needed zero code changes for for_each — WorkflowStep already has
        the field (For-Each Fan-Out increment); this only proves the LLM-facing JSON shape
        round-trips through _build_plan_selection unchanged, same as the happy-path chain test."""
        parsed = {
            "kind": "plan",
            "steps": [
                {
                    "id": "detect", "capability": "claims.anomaly", "for_each": "$var.claim_ids",
                    "input": {"claim_id": "$item"}, "depends_on": [],
                },
                {
                    "id": "report", "capability": "reporting.render",
                    "input": {"title": "Anomalies", "data": "$steps.detect.items", "format": "csv"},
                    "depends_on": ["detect"],
                },
            ],
            "payload": {"claim_ids": ["C1", "C2", "C3"]},
            "rationale": "fan out anomaly detection over multiple claims",
        }

        selection = _build_plan_selection(parsed, self._capabilities())

        assert selection.kind == "plan"
        definition = selection.plan_definition
        assert definition["steps"][0]["for_each"] == "$var.claim_ids"
        assert definition["steps"][0]["input"] == {"claim_id": "$item"}
        assert definition["steps"][1]["input"]["data"] == "$steps.detect.items"

    def test_item_placeholder_without_for_each_raises(self):
        """Exercises the SAME WorkflowGraph check the registered-workflow path already gets — no
        second validator for the ad hoc path."""
        parsed = {
            "kind": "plan",
            "steps": [
                {"id": "s1", "capability": "claims.anomaly", "input": {"claim_id": "$item"}, "depends_on": []},
            ],
        }
        with pytest.raises(Exception):  # InvalidWorkflowGraph: $item used without for_each
            _build_plan_selection(parsed, self._capabilities())

    def test_dangling_for_each_steps_reference_raises(self):
        parsed = {
            "kind": "plan",
            "steps": [
                {"id": "a", "capability": "claims.anomaly", "input": {}, "depends_on": []},
                {
                    "id": "b", "capability": "claims.anomaly", "for_each": "$steps.ghost",
                    "input": {"claim_id": "$item"}, "depends_on": [],
                },
            ],
        }
        with pytest.raises(Exception):  # InvalidWorkflowGraph: dangling for_each step reference
            _build_plan_selection(parsed, self._capabilities())


class TestCorrectFalseMemoryClaim:
    """Direct, isolated unit tests of the deterministic backstop — no LLM, no registry, just the
    pure correction logic."""

    def _selection(self, rationale: str) -> Selection:
        return Selection(kind="none", rationale=rationale, direct_reply="answer text")

    def test_corrects_when_no_context_and_a_false_claim(self):
        selection = self._selection("already known from prior conversation memory")
        result = _correct_false_memory_claim(selection, recent_turns=None, recalled_context=None)
        assert "prior conversation" not in result.rationale.lower()
        assert "general/background knowledge" in result.rationale

    def test_leaves_untouched_when_recent_turns_present(self):
        selection = self._selection("resolved from prior conversation turns")
        result = _correct_false_memory_claim(
            selection, recent_turns=[{"role": "user", "text": "hi"}], recalled_context=None
        )
        assert result.rationale == selection.rationale

    def test_leaves_untouched_when_recalled_context_present(self):
        selection = self._selection("recalled from an earlier session")
        result = _correct_false_memory_claim(selection, recent_turns=None, recalled_context="past analysis notes")
        assert result.rationale == selection.rationale

    def test_leaves_untouched_when_rationale_makes_no_memory_claim(self):
        selection = self._selection("this is general knowledge about the domain")
        result = _correct_false_memory_claim(selection, recent_turns=None, recalled_context=None)
        assert result.rationale == selection.rationale

    def test_never_touches_direct_reply(self):
        """The correction must only ever affect the internal rationale — the actual user-facing
        answer text is a completely separate field and must be untouched either way."""
        selection = self._selection("already known from prior conversation memory")
        result = _correct_false_memory_claim(selection, recent_turns=None, recalled_context=None)
        assert result.direct_reply == "answer text"


@pytest.mark.asyncio
class TestSelectCapabilityOrWorkflowPlanDegradation:
    """End-to-end through select_capability_or_workflow: a structurally malformed ad hoc plan
    must degrade to the same kind="none"/direct_reply=None fallback signal malformed JSON gets —
    no new failure category, per the plan's own design."""

    async def test_valid_plan_selection_end_to_end(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("claims.anomaly"))
        registry.register(_FakeCapability("reporting.render"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter(
            {
                "kind": "plan",
                "steps": [
                    {"id": "detect", "capability": "claims.anomaly", "input": {"claim_id": "$var.claim_id"}, "depends_on": []},
                    {
                        "id": "report", "capability": "reporting.render",
                        "input": {"data": "$steps.detect.anomalies", "format": "csv"}, "depends_on": ["detect"],
                    },
                ],
                "payload": {"claim_id": "C1"},
                "rationale": "chain",
            }
        )
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("find anomalies and report them", _ctx())
        assert selection.kind == "plan"
        assert selection.plan_definition is not None
        assert len(selection.plan_definition["steps"]) == 2

    async def test_malformed_plan_degrades_to_none_with_no_reply(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("claims.anomaly"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter(
            {
                "kind": "plan",
                "steps": [
                    {"id": "a", "capability": "claims.anomaly", "input": {"x": "$steps.b"}, "depends_on": ["b"]},
                    {"id": "b", "capability": "claims.anomaly", "input": {"x": "$steps.a"}, "depends_on": ["a"]},
                ],
            }
        )
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        selection = await select_capability_or_workflow("do a cyclical thing", _ctx())
        assert selection.kind == "none"
        assert selection.direct_reply is None


@pytest.mark.asyncio
class TestReplanContext:
    """select_capability_or_workflow's optional replan_context param — an extra system message
    steering the model away from repeating a just-failed selection. None (the default, and every
    call site before app/graph/nodes/observe.py existed) must leave the prompt untouched."""

    async def test_replan_context_absent_leaves_prompt_at_two_messages(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("hello", _ctx())
        assert len(fake.messages) == 2  # system (catalogue), user — unchanged from before this param existed
        assert fake.messages[-1] == {"role": "user", "content": "hello"}

    async def test_replan_context_present_adds_a_retry_system_message(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("hello", _ctx(), replan_context="a.cap failed: timeout")
        assert len(fake.messages) == 3
        assert fake.messages[1]["role"] == "system"
        assert "a.cap failed: timeout" in fake.messages[1]["content"]
        assert "DIFFERENT" in fake.messages[1]["content"]
        assert fake.messages[-1] == {"role": "user", "content": "hello"}


@pytest.mark.asyncio
class TestCurrentDateInPrompt:
    """The real current UTC date/time is folded into the existing first system message (not a new
    message) so the selector can resolve relative time language ("today", "this week") into a
    real timestamp for a workflow variable like executive.claims_risk_briefing's `since`."""

    async def test_current_year_appears_in_the_system_message(self, monkeypatch):
        import datetime as dt

        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("hello", _ctx())

        current_year = str(dt.datetime.now(dt.timezone.utc).year)
        assert fake.messages[0]["role"] == "system"
        assert current_year in fake.messages[0]["content"]
        # message count is unaffected — folded into the existing prompt, not a new message
        assert len(fake.messages) == 2


@pytest.mark.asyncio
class TestRecalledContext:
    """select_capability_or_workflow's optional recalled_context param — the Memory Layer's
    "continue yesterday's revenue analysis" case (app/memory/recall.py). None (the default, and
    every turn with nothing relevant recalled) must leave the prompt untouched."""

    async def test_recalled_context_absent_leaves_prompt_at_two_messages(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("hello", _ctx())
        assert len(fake.messages) == 2
        assert fake.messages[-1] == {"role": "user", "content": "hello"}

    async def test_recalled_context_present_adds_a_memory_system_message(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        recalled = "- (analysis) Revenue integrity analysis on claim CLM0657298413 found tariff gaps."
        await select_capability_or_workflow("continue that analysis", _ctx(), recalled_context=recalled)
        assert len(fake.messages) == 3
        assert fake.messages[1]["role"] == "system"
        assert recalled in fake.messages[1]["content"]
        assert fake.messages[-1] == {"role": "user", "content": "continue that analysis"}

    async def test_recalled_context_and_replan_context_both_present(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow(
            "hello", _ctx(), replan_context="a.cap failed: timeout", recalled_context="- (analysis) prior context"
        )
        assert len(fake.messages) == 4
        assert "prior context" in fake.messages[1]["content"]
        assert "DIFFERENT" in fake.messages[2]["content"]


@pytest.mark.asyncio
class TestRecentArtifact:
    """select_capability_or_workflow's optional recent_artifact param — Editable Artifacts'
    "turn this report into slides" case (app/artifacts/context.py). None (the default, and every
    turn with no artifact to project) must leave the prompt untouched; when present, the LLM may
    set edits_artifact_id in its response."""

    async def test_recent_artifact_absent_leaves_prompt_at_two_messages(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("hello", _ctx())
        assert len(fake.messages) == 2
        assert fake.messages[-1] == {"role": "user", "content": "hello"}

    async def test_recent_artifact_present_adds_a_system_message(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter(
            {"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi", "edits_artifact_id": "art-1"}
        )
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        recent = {"artifact_id": "art-1", "type": "document", "filename": "report.pdf", "source_title": "Q1 Report"}
        selection = await select_capability_or_workflow("turn this into slides", _ctx(), recent_artifact=recent)
        assert len(fake.messages) == 3
        assert fake.messages[1]["role"] == "system"
        assert "art-1" in fake.messages[1]["content"]
        assert fake.messages[-1] == {"role": "user", "content": "turn this into slides"}
        assert selection.edits_artifact_id == "art-1"

    async def test_recent_artifact_and_recalled_context_and_replan_context_all_present(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow(
            "hello", _ctx(), replan_context="a.cap failed: timeout", recalled_context="- (analysis) prior context",
            recent_artifact={"artifact_id": "art-1", "type": "table"},
        )
        assert len(fake.messages) == 5
        assert "art-1" in fake.messages[1]["content"]
        assert "prior context" in fake.messages[2]["content"]
        assert "DIFFERENT" in fake.messages[3]["content"]


@pytest.mark.asyncio
class TestRecentTurns:
    """select_capability_or_workflow's optional recent_turns param
    (app/graph/nodes/_conversation_history.py) — closes the real "that claim"/"the first one we
    looked at" gap found live: a bounded transcript of THIS SAME conversation's own prior turns,
    distinct from recalled_context (which searches PAST conversations). None (the default, and
    every turn with no prior history) must leave the prompt untouched."""

    async def test_recent_turns_absent_leaves_prompt_at_two_messages(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("hello", _ctx())
        assert len(fake.messages) == 2
        assert fake.messages[-1] == {"role": "user", "content": "hello"}

    async def test_recent_turns_present_adds_a_transcript_system_message(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        turns = [
            {"role": "user", "text": "Can you pull up claim CLM0657298413?"},
            {"role": "assistant", "text": "Claim CLM0657298413 is not ready to submit."},
        ]
        await select_capability_or_workflow("give me the report on that claim", _ctx(), recent_turns=turns)
        assert len(fake.messages) == 3
        assert fake.messages[1]["role"] == "system"
        assert "CLM0657298413" in fake.messages[1]["content"]
        assert fake.messages[-1] == {"role": "user", "content": "give me the report on that claim"}

    async def test_recent_turns_and_recent_artifact_and_recalled_context_and_replan_context_all_present(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "none", "name": None, "payload": {}, "rationale": "x", "direct_reply": "hi"})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow(
            "hello", _ctx(), replan_context="a.cap failed: timeout", recalled_context="- (analysis) prior context",
            recent_artifact={"artifact_id": "art-1", "type": "table"},
            recent_turns=[{"role": "user", "text": "earlier turn"}],
        )
        assert len(fake.messages) == 6
        assert "earlier turn" in fake.messages[1]["content"]
        assert "art-1" in fake.messages[2]["content"]
        assert "prior context" in fake.messages[3]["content"]
        assert "DIFFERENT" in fake.messages[4]["content"]


class TestCapabilityContextFromState:
    def test_reads_connection_id_from_turn_input_not_routing_decision(self):
        from app.core.graph_state import TurnInput

        state = {
            "conversation_id": "conv-1",
            "tenant_id": "tenant-1",
            "user": UserContext(user_id="u1", tenant_id="tenant-1", roles=["org_admin"]),
            "turn_input": TurnInput(text="hi", connection_id_hint="conn-1"),
        }
        ctx = capability_context_from_state(state)
        assert ctx.connection_id == "conn-1"
        assert ctx.tenant_id == "tenant-1"
        assert ctx.roles == ["org_admin"]

    def test_tenant_id_comes_from_user_not_the_pre_resolved_state_tenant_id(self):
        """state["tenant_id"] is conversations.py's already-resolved *internal* tenant UUID
        (used for its own repository calls); CapabilityContext.tenant_id must be the *external*
        org id off the verified JWT (state["user"].tenant_id) — every downstream adapter
        (PostgresAuditSink, ConnectionSecretResolver, ...) re-resolves the external id itself and
        would otherwise resolve/create a second, wrong, connection-less tenant. Found by running
        a real Claimify-backed capability through the conversational graph end-to-end."""
        from app.core.graph_state import TurnInput

        state = {
            "conversation_id": "conv-1",
            "tenant_id": "11111111-1111-1111-1111-111111111111",  # the pre-resolved internal UUID
            "user": UserContext(user_id="u1", tenant_id="real-external-org-id", roles=["org_admin"]),
            "turn_input": TurnInput(text="hi"),
        }
        ctx = capability_context_from_state(state)
        assert ctx.tenant_id == "real-external-org-id"


class TestHintedUploadDataset:
    """`_hinted_upload_dataset` — the fix for the gap frontend integration testing found:
    `connection_id_hint` was only ever checked against registered `Connection` rows, never against
    `structured_datasets`, so a frontend hinting an uploaded dataset's id had no effect on capability
    selection at all. Real Postgres exercise (uploads via the real route), matching this suite's
    established convention (see test_dashboard.py's own docstring) rather than a fake DB layer."""

    @pytest.fixture
    async def org_id(self):
        import uuid as _uuid

        from app.core.database import async_session as _async_session
        from app.core.phi_vault_database import phi_vault_session
        from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
        from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
        from app.models.tenant import Tenant
        from sqlalchemy import delete, select as sa_select

        org = f"test-org-{_uuid.uuid4()}"
        yield org

        async with _async_session() as session:
            tenant = (
                await session.execute(sa_select(Tenant).where(Tenant.chatbot_platform_org_id == org))
            ).scalar_one_or_none()
            if tenant is not None:
                dataset_ids_subq = sa_select(StructuredDataset.dataset_id).where(StructuredDataset.tenant_id == tenant.tenant_id)
                await session.execute(delete(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id.in_(dataset_ids_subq)))
                await session.execute(delete(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id.in_(dataset_ids_subq)))
                await session.execute(delete(StructuredDataset).where(StructuredDataset.tenant_id == tenant.tenant_id))
                await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant.tenant_id))
            await session.commit()

        if tenant is not None:
            async with phi_vault_session() as session:
                await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant.tenant_id))
                await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant.tenant_id))
                await session.commit()

    async def _upload(self, org_id: str, csv_bytes: bytes) -> str:
        import asyncio
        import io

        from app.api.v2 import data_uploads as data_uploads_module
        from app.api.v2.data_uploads import upload_tabular_dataset
        from app.core.database import async_session as _async_session
        from fastapi import UploadFile

        # Upload is asynchronous (data_uploads.py's module docstring) — status only reaches
        # "ready" once the background task finishes, and _hinted_upload_dataset requires exactly
        # that, so this must wait for it rather than just the initial "ingesting" response.
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        before = set(data_uploads_module._background_ingestion_tasks)
        async with _async_session() as db:
            result = await upload_tabular_dataset(
                file=UploadFile(file=io.BytesIO(csv_bytes), filename="upload.csv"),
                display_name="Hint Test Dataset",
                user=admin,
                db=db,
            )
        new_tasks = data_uploads_module._background_ingestion_tasks - before
        await asyncio.gather(*new_tasks)
        return result.dataset_id

    async def test_returns_none_when_no_hint(self):
        from app.graph.nodes._capability_selection import _hinted_upload_dataset

        ctx = CapabilityContext(tenant_id="tenant-1", user_id="u1", roles=["org_admin"])
        assert await _hinted_upload_dataset(ctx) is None

    async def test_returns_none_when_hint_is_not_a_uuid(self):
        from app.graph.nodes._capability_selection import _hinted_upload_dataset

        ctx = CapabilityContext(tenant_id="tenant-1", user_id="u1", roles=["org_admin"], connection_id="not-a-uuid")
        assert await _hinted_upload_dataset(ctx) is None

    async def test_returns_none_for_unknown_tenant(self):
        import uuid as _uuid

        from app.graph.nodes._capability_selection import _hinted_upload_dataset

        ctx = CapabilityContext(
            tenant_id="no-such-tenant", user_id="u1", roles=["org_admin"], connection_id=str(_uuid.uuid4())
        )
        assert await _hinted_upload_dataset(ctx) is None

    async def test_resolves_a_real_uploaded_dataset(self, org_id):
        from app.graph.nodes._capability_selection import _hinted_upload_dataset

        dataset_id = await self._upload(org_id, b"department,documentation_minutes\nCardiology,42\n")
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)

        result = await _hinted_upload_dataset(ctx)
        assert result["dataset_id"] == dataset_id
        assert result["display_name"] == "Hint Test Dataset"
        # Column names ride along so `_require_dataset_grounding` can tell a question about THIS
        # dataset from an unrelated one without a second round trip.
        assert set(result["column_names"]) == {"department", "documentation_minutes"}

    async def test_returns_none_for_a_dataset_belonging_to_another_tenant(self, org_id):
        """Cross-tenant existence must stay hidden here exactly like everywhere else in this
        codebase — a hallucinated or wrong-tenant connection_id_hint must never leak whether some
        OTHER tenant's dataset id exists."""
        import uuid as _uuid

        from app.graph.nodes._capability_selection import _hinted_upload_dataset

        dataset_id = await self._upload(org_id, b"department,documentation_minutes\nCardiology,42\n")
        other_org = f"test-org-{_uuid.uuid4()}"
        ctx = CapabilityContext(tenant_id=other_org, user_id="intruder", roles=["org_admin"], connection_id=dataset_id)

        assert await _hinted_upload_dataset(ctx) is None


@pytest.mark.asyncio
class TestUploadedDatasetSelectionPromptInjection:
    """End-to-end proof of the fix: a real uploaded dataset's id, passed as connection_id_hint,
    actually reaches the selection LLM's prompt (not just the CapabilityContext, which was already
    true before this fix and was NOT the gap) and actually round-trips into the returned
    Selection.connection_id when the model picks it."""

    async def test_hint_block_reaches_the_prompt_and_connection_id_round_trips(self, monkeypatch):
        from app.graph.nodes._capability_selection import _hinted_upload_dataset

        registry = CapabilityRegistry()
        registry.register(_FakeCapability("data.query_uploads"))
        registry.register(_FakeCapability("data.query"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        # Real DB lookup replaced with a fake — this test is about the prompt/selection plumbing,
        # not re-proving _hinted_upload_dataset's own DB behavior (covered by TestHintedUploadDataset).
        fake_dataset = {"dataset_id": "11111111-1111-1111-1111-111111111111", "display_name": "March Physician Efficiency"}
        monkeypatch.setattr(
            "app.graph.nodes._capability_selection._hinted_upload_dataset",
            lambda ctx: _fake_awaitable(fake_dataset),
        )
        fake = _FakeRouter(
            {
                "kind": "capability", "name": "data.query_uploads",
                "payload": {"question": "What is the average documentation time?"},
                "connection_id": fake_dataset["dataset_id"],
                "rationale": "the user has a dataset selected", "direct_reply": None,
            }
        )
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        ctx = CapabilityContext(
            tenant_id="tenant-1", user_id="user-1", roles=["org_admin"], connection_id=fake_dataset["dataset_id"]
        )
        selection = await select_capability_or_workflow("What is the average documentation time?", ctx)

        hint_messages = [m["content"] for m in fake.messages if "March Physician Efficiency" in m.get("content", "")]
        assert len(hint_messages) == 1, "the hint block must reach the LLM prompt exactly once"
        assert fake_dataset["dataset_id"] in hint_messages[0]
        assert "data.query_uploads" in hint_messages[0]

        # And the round trip: the LLM's chosen connection_id survives _enforce_connection_disambiguation
        # untouched, since "tabular" never appears in multi_connections_by_type (built solely from
        # registered Connection rows, never from uploaded datasets) — confirming no extra gating
        # silently discards a correct selection.
        assert selection.kind == "capability"
        assert selection.name == "data.query_uploads"
        assert selection.connection_id == fake_dataset["dataset_id"]

    async def test_no_hint_means_byte_identical_prompt(self, monkeypatch):
        """The other half of the safety claim: a turn with no connection_id_hint at all must see
        the exact same prompt as before this fix — no accidental behavior change for the (today,
        overwhelmingly common) case of a chat message with no dataset selected."""
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("a.cap"))
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_capability_registry", lambda: registry)
        monkeypatch.setattr("app.graph.nodes._capability_selection.get_workflow_registry", lambda: WorkflowRegistry())
        fake = _FakeRouter({"kind": "capability", "name": "a.cap", "payload": {"value": "x"}, "rationale": "fits", "direct_reply": None})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await select_capability_or_workflow("do the thing", _ctx())  # _ctx() sets no connection_id

        # Base system prompt + the trailing user message — no hint block appended in between.
        assert len(fake.messages) == 2
        assert all("uploaded dataset" not in m["content"] for m in fake.messages)


async def _fake_awaitable(value):
    return value


class TestRequireDatasetGrounding:
    """A question about the dataset the user has open must be answered from that dataset.

    Live failure (2026-08-10, analyst field test): asked what data-quality limitations affected the
    selected dataset, the selector chose nothing at all and the answer described ICD-10/SNOMED code
    mixing, implausible lengths of stay and zip-code suppression — none of which exist in the
    dataset — while missing the real limitations (31% of values exactly zero, 124 of 385 metrics
    covering fewer than 30 clinicians, one reporting period). Fluent, confident, ungrounded.
    """

    def _dataset(self):
        return {
            "dataset_id": "11111111-2222-3333-4444-555555555555",
            "display_name": "Epic Signal - December 2024",
            "column_names": ["Clinician Name", "Specialty", "Value"],
        }

    def _caps(self):
        from app.graph.nodes._capability_selection import _SCHEMA_GROUNDING_CAPABILITY
        return {_SCHEMA_GROUNDING_CAPABILITY: object()}

    def _none(self, rationale="no capability fits"):
        return Selection(kind="none", rationale=rationale, direct_reply="a fluent generic answer")

    def test_a_dataset_question_answered_from_nothing_is_grounded(self):
        from app.graph.nodes._capability_selection import (
            _SCHEMA_GROUNDING_CAPABILITY, _require_dataset_grounding,
        )
        result = _require_dataset_grounding(
            self._none(),
            user_text="What data-quality limitations could affect conclusions from this dataset?",
            dataset=self._dataset(), capabilities_by_name=self._caps(),
        )
        assert result.kind == "capability"
        # `name` specifically: planner.py reads `selection.name`, and `model_copy` does not
        # validate, so a correction that sets any other attribute produces a nameless selection
        # the executor rejects as an unknown tool — which is how this shipped broken once.
        assert result.name == _SCHEMA_GROUNDING_CAPABILITY
        assert set(Selection.model_fields) >= {"name", "payload"}
        assert result.connection_id == self._dataset()["dataset_id"]
        assert result.direct_reply is None, "the ungrounded prose must not survive the correction"

    def test_a_question_naming_a_real_column_is_grounded(self):
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        result = _require_dataset_grounding(
            self._none(), user_text="Is specialty reliable here?",
            dataset=self._dataset(), capabilities_by_name=self._caps(),
        )
        assert result.kind == "capability"
        assert result.name is not None

    def test_a_single_distinctive_column_word_is_enough(self):
        """Requiring every token of a column name missed "coaching a clinician in the
        highest-workload cohort" — `Clinician Name` needs "name", `Clinician Type` needs "type" —
        and the answer came back as generic coaching advice containing no data at all."""
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        result = _require_dataset_grounding(
            self._none(),
            user_text="If you were coaching a clinician in the highest-workload cohort, what "
                      "three behaviours would you investigate first?",
            dataset=self._dataset(), capabilities_by_name=self._caps(),
        )
        assert result.kind == "capability"

    def test_short_column_tokens_do_not_capture_every_message(self):
        """An `id` or `no` column must not make unrelated small talk look like a dataset question."""
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        dataset = dict(self._dataset(), column_names=["id", "no", "Value"])
        selection = self._none()
        result = _require_dataset_grounding(
            selection, user_text="ok, no problem — thanks for the id",
            dataset=dataset, capabilities_by_name=self._caps(),
        )
        assert result is selection

    def test_an_unrelated_question_is_left_alone(self):
        """A selected dataset does not make every message about it. Forcing a schema lookup on
        "what time zone are you in?" would be a different kind of wrong answer."""
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        selection = self._none()
        result = _require_dataset_grounding(
            selection, user_text="Thanks, what time zone are you in?",
            dataset=self._dataset(), capabilities_by_name=self._caps(),
        )
        assert result is selection

    def test_a_real_capability_choice_is_never_overridden(self):
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        selection = Selection(
            kind="capability", capability="data.query_uploads", rationale="query it",
        )
        result = _require_dataset_grounding(
            selection, user_text="how many clinicians in this dataset?",
            dataset=self._dataset(), capabilities_by_name=self._caps(),
        )
        assert result is selection

    def test_no_selected_dataset_means_no_correction(self):
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        selection = self._none()
        result = _require_dataset_grounding(
            selection, user_text="what limitations does this dataset have?",
            dataset=None, capabilities_by_name=self._caps(),
        )
        assert result is selection

    def test_the_correction_preserves_the_models_stated_reason(self):
        """The model's own rationale is evidence about why it declined; discarding it would hide
        the failure the correction exists to surface."""
        from app.graph.nodes._capability_selection import _require_dataset_grounding
        result = _require_dataset_grounding(
            self._none("none of the capabilities generate a narrative about data quality"),
            user_text="data-quality limitations of this dataset?",
            dataset=self._dataset(), capabilities_by_name=self._caps(),
        )
        assert "narrative about data quality" in result.rationale
        assert "Automatically corrected" in result.rationale
