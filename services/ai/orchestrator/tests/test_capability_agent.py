"""
`capability_agent_node` — invokes through `HostCapabilityInvoker`/`Planner`/`ExecutionEngine`
(monkeypatched at the one seam that would otherwise need a real Postgres session, matching
`test_action_approval_flow.py`'s `_FakeRouter` faking discipline) and formats the result into
`ToolCall`/`AgentOutput`/`ArtifactRef`/`final_response`.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from pydantic import BaseModel

from app.core.graph_state import AgentName, ExecutionPlan, PlanStep, TurnInput, UserContext
from app.graph.nodes.capability_agent import capability_agent_node
from shared.fabric.composition import WorkflowDefinition, WorkflowStep
from shared.fabric.contracts import (
    ApprovalRequired,
    CapabilityDescriptor,
    CapabilityError,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityResult,
    ErrorInfo,
    HealthStatus,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry
from shared.llm.client import LLMResponse, LLMUsage


def _fake_llm_response(content: str) -> LLMResponse:
    return LLMResponse(
        content=content,
        usage=LLMUsage(provider="fake", model="fake", prompt_tokens=1, completion_tokens=1, total_tokens=2, latency_ms=1),
    )


def _state(kind: str, name: str, payload: dict | None = None, *, plan_definition: dict | None = None) -> dict:
    overrides = {"kind": kind, "name": name, "payload": payload or {}}
    if plan_definition is not None:
        overrides["plan_definition"] = plan_definition
    return {
        "conversation_id": "conv-1",
        "tenant_id": "tenant-1",
        "user": UserContext(user_id="u1", tenant_id="tenant-1", roles=["org_admin"]),
        "turn_input": TurnInput(text="what's going on with claim X?"),
        "plan": ExecutionPlan(
            steps=[
                PlanStep(
                    step_id=str(uuid.uuid4()), agent=AgentName.CAPABILITY, goal="what's going on with claim X?",
                    input_overrides=overrides,
                )
            ],
            rationale="test",
        ),
        "routing_decision": None,
    }


class _FakeInvoker:
    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc
        self.calls = []

    async def invoke(self, name, request, ctx, *, version=None):
        self.calls.append((name, request.payload))
        if self._exc:
            raise self._exc
        return self._result


@pytest.fixture(autouse=True)
def patch_invoker(monkeypatch):
    """Patches the class method so every construction site (`HostCapabilityInvoker()`) in the
    node under test uses the fake — same technique test_workflow_api.py's docstring describes
    for keeping formatting tests DB-free."""
    state = {"invoker": None}

    async def fake_invoke(self, name, request, ctx, *, version=None):
        return await state["invoker"].invoke(name, request, ctx, version=version)

    monkeypatch.setattr("app.fabric.adapters.HostCapabilityInvoker.invoke", fake_invoke)
    return state


def _set_invoker(patch_invoker, invoker):
    patch_invoker["invoker"] = invoker


@pytest.mark.asyncio
class TestCapabilityInvocation:
    async def test_answer_field_passes_through_without_a_summarization_call(self, patch_invoker, monkeypatch):
        result = CapabilityResult(
            success=True, capability="knowledge.answer", version="0.1.0",
            output={"answer": "It's fine.", "confidence_score": 0.9}, correlation_id="corr-1",
        )
        _set_invoker(patch_invoker, _FakeInvoker(result=result))

        def boom(*a, **k):
            raise AssertionError("summarization must not be called when output.answer is present")
        monkeypatch.setattr("app.providers.model_router.get_model_router", boom)

        update = await capability_agent_node(_state("capability", "knowledge.answer", {"question": "x"}))
        assert update["final_response"] == "It's fine."
        assert update["agent_outputs"]["capability"].confidence == 0.9
        assert update["tool_calls"][0].status == "succeeded"

    async def test_no_answer_field_triggers_summarization(self, patch_invoker, monkeypatch):
        result = CapabilityResult(
            success=True, capability="claims.validate", version="0.1.0",
            output={"vetting_status": "PASS", "findings": []}, correlation_id="corr-2",
        )
        _set_invoker(patch_invoker, _FakeInvoker(result=result))

        class _FakeRouter:
            async def chat_with_usage(self, messages, task, temperature=0.0):
                return _fake_llm_response("The claim passed validation with no findings.")

        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _FakeRouter())

        update = await capability_agent_node(_state("capability", "claims.validate", {"claim_id": "C1"}))
        assert update["final_response"] == "The claim passed validation with no findings."

    async def test_table_shaped_output_becomes_an_artifact(self, patch_invoker, monkeypatch):
        result = CapabilityResult(
            success=True, capability="data.query", version="1.0.0",
            output={"answer": "Here you go.", "data": [{"a": 1}, {"a": 2}]}, correlation_id="corr-3",
        )
        _set_invoker(patch_invoker, _FakeInvoker(result=result))

        update = await capability_agent_node(_state("capability", "data.query", {"question": "x"}))
        assert len(update["artifacts"]) == 1
        assert update["artifacts"][0].type == "table"

    async def test_document_shaped_output_becomes_an_artifact(self, patch_invoker, monkeypatch):
        result = CapabilityResult(
            success=True, capability="reporting.render", version="0.1.0",
            output={"format": "csv", "filename": "report.csv", "content_base64": "YWJj", "content_type": "text/csv"},
            correlation_id="corr-4",
        )
        _set_invoker(patch_invoker, _FakeInvoker(result=result))

        class _FakeRouter:
            async def chat_with_usage(self, messages, task, temperature=0.0):
                return _fake_llm_response("Here's your report.")

        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _FakeRouter())

        update = await capability_agent_node(_state("capability", "reporting.render", {}))
        assert len(update["artifacts"]) == 1
        assert update["artifacts"][0].type == "document"

    async def test_capability_failure_is_formatted_honestly_not_raised(self, patch_invoker):
        result = CapabilityResult(
            success=False, capability="claims.validate", version="0.1.0",
            error=ErrorInfo(code="boom", message="upstream unavailable"),
        )
        _set_invoker(patch_invoker, _FakeInvoker(result=result))

        update = await capability_agent_node(_state("capability", "claims.validate", {"claim_id": "C1"}))
        assert update["tool_calls"][0].status == "failed"
        assert "upstream unavailable" in update["final_response"]
        assert "agent_outputs" not in update

    async def test_capability_error_is_caught_not_raised(self, patch_invoker):
        _set_invoker(patch_invoker, _FakeInvoker(exc=CapabilityError("nope")))

        update = await capability_agent_node(_state("capability", "claims.validate", {"claim_id": "C1"}))
        assert update["tool_calls"][0].status == "failed"
        assert "wasn't able to do that" in update["final_response"]

    async def test_approval_required_is_caught_defensively(self, patch_invoker):
        """Not expected to fire given the catalogue filter, but must never crash the turn if it
        somehow does — see ADR-005/the capability_agent module docstring."""
        _set_invoker(patch_invoker, _FakeInvoker(exc=ApprovalRequired("needs a human")))

        update = await capability_agent_node(_state("capability", "some.gated_cap", {}))
        assert update["tool_calls"][0].status == "failed"
        assert "needs human approval" in update["final_response"]
        assert update["tool_calls"][0].requires_approval is False  # governance_gate stays untouched


class _PlanFakeInput(BaseModel):
    value: str = ""


class _PlanFakeOutput(BaseModel):
    ok: bool = True


class _FakeCapability:
    """Same fixture shape as tests/test_capability_selection.py's own — just enough to satisfy
    the Capability protocol so CapabilityHost.describe()/is_enabled() can resolve it for real."""

    def __init__(self, name: str, *, required_roles=None):
        self.descriptor = CapabilityDescriptor(
            name=name, version="0.1.0", title=name, description=f"Test capability {name}.",
            category="test", stability=Stability.STABLE,
            permissions=CapabilityPermissions(required_roles=required_roles or []),
            input_model=_PlanFakeInput, output_model=_PlanFakeOutput,
        )

    async def execute(self, request, ctx) -> CapabilityResult:
        return CapabilityResult(success=True, capability=self.descriptor.name, version=self.descriptor.version, output={})

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


def _plan_definition(steps: list[WorkflowStep], *, name: str = "adhoc_test") -> dict:
    return WorkflowDefinition(
        name=name, version="0.0.0", title="Ad hoc plan", description="test",
        steps=steps, read_only=True, required_permissions=[],
        expected_outputs=[s.id for s in steps],
    ).model_dump(mode="json")


@pytest.mark.asyncio
class TestPlanInvocation:
    """kind="plan" — an ad hoc, LLM-composed multi-step task graph. Exercises the REAL
    Planner.plan()/ExecutionEngine.execute()/_format_workflow_result path (only
    HostCapabilityInvoker.invoke and the lifecycle store's DB call are faked — matching
    test_workflow_api.py's "keep formatting tests DB-free" discipline referenced in this
    module), proving a plan reuses the exact same formatting a registered workflow gets, with
    zero new code in that path."""

    @pytest.fixture(autouse=True)
    def _no_db_lifecycle(self, monkeypatch):
        async def always_enabled(self, name, version):
            return True
        monkeypatch.setattr("app.fabric.adapters.PostgresLifecycleStore.is_enabled", always_enabled)

    async def test_multi_step_plan_reuses_workflow_formatting_and_builds_artifacts_from_each_step(
        self, patch_invoker, monkeypatch
    ):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("claims.anomaly"))
        registry.register(_FakeCapability("reporting.render"))
        monkeypatch.setattr("app.graph.nodes.capability_agent.get_capability_registry", lambda: registry)

        steps = [
            WorkflowStep(id="detect", capability="claims.anomaly", input={"claim_id": "$var.claim_id"}, depends_on=[]),
            WorkflowStep(
                id="report", capability="reporting.render",
                input={"data": "$steps.detect.anomalies", "format": "csv"}, depends_on=["detect"],
            ),
        ]
        plan_definition = _plan_definition(steps)

        results_by_name = {
            "claims.anomaly": CapabilityResult(
                success=True, capability="claims.anomaly", version="0.1.0",
                output={"anomalies": [{"remark_code": "X"}], "data": [{"remark_code": "X"}]}, correlation_id="c1",
            ),
            "reporting.render": CapabilityResult(
                success=True, capability="reporting.render", version="0.1.0",
                output={"filename": "r.csv", "content_base64": "YWJj", "content_type": "text/csv"}, correlation_id="c2",
            ),
        }

        class _MultiInvoker:
            async def invoke(self, name, request, ctx, *, version=None):
                return results_by_name[name]

        _set_invoker(patch_invoker, _MultiInvoker())

        class _FakeRouter:
            async def chat_with_usage(self, messages, task, temperature=0.0):
                return _fake_llm_response("Found one anomaly and rendered a CSV report.")

        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _FakeRouter())

        update = await capability_agent_node(_state("plan", None, {"claim_id": "C1"}, plan_definition=plan_definition))

        assert update["tool_calls"][0].status == "succeeded"
        assert update["tool_calls"][0].tool_name == "workflow:adhoc_test"
        artifact_types = {a.type for a in update["artifacts"]}
        # one table/document per step's shaped output, plus one workflow_editor for the whole plan
        assert artifact_types == {"table", "document", "workflow_editor"}
        assert update["final_response"] == "Found one anomaly and rendered a CSV report."

    async def test_unresolvable_capability_in_plan_is_a_clean_apology(self, patch_invoker, monkeypatch):
        registry = CapabilityRegistry()  # "claims.anomaly" deliberately not registered
        monkeypatch.setattr("app.graph.nodes.capability_agent.get_capability_registry", lambda: registry)

        steps = [WorkflowStep(id="detect", capability="claims.anomaly", input={}, depends_on=[])]
        plan_definition = _plan_definition(steps)

        update = await capability_agent_node(_state("plan", None, {}, plan_definition=plan_definition))
        assert update["tool_calls"][0].status == "failed"
        assert "wasn't able to do that" in update["final_response"]
