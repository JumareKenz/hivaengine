"""
`plan_node`'s delegation to `select_capability_or_workflow` — sibling to test_planner_fallback.py,
which pins `_fallback_plan()` itself. Proves: each `Selection` variant produces the right
`PlanStep`/zero-step-plan shape, and `wants_action=True` never calls the selector at all (the
safety property `TurnInput.wants_action`'s docstring describes — nothing that pauses for human
approval may hinge on an ambiguous model guess).
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import pytest

from app.core.graph_state import AgentName, TurnInput, UserContext
from app.graph.nodes._capability_selection import Selection
from app.graph.nodes.planner import _fallback_plan, plan_node


def _state(text: str, *, wants_action: bool = False) -> dict:
    return {
        "conversation_id": "conv-1",
        "tenant_id": "tenant-1",
        "user": UserContext(user_id="u1", tenant_id="tenant-1", roles=["org_admin"]),
        "turn_input": TurnInput(text=text, wants_action=wants_action),
    }


@pytest.mark.asyncio
class TestCapabilitySelectionDelegation:
    @pytest.fixture(autouse=True)
    def _no_real_recall(self, monkeypatch):
        """Keeps this file's tests DB-free and deterministic — the Memory Layer's own recall
        behavior is covered directly in tests/test_memory_store.py; this file only needs to prove
        plan_node forwards whatever recall_memories returns."""

        async def fake_recall(*, tenant_id, user_id, query, workspace_id=None):
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recall_memories", fake_recall)

        async def fake_recent_artifact(conversation_id, *, target_artifact_id=None):
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recent_artifact_context", fake_recent_artifact)

        async def fake_recent_turns(conversation_id, *, current_user_text):
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recent_turns_context", fake_recent_turns)

    async def test_capability_selection_becomes_a_capability_step(self, monkeypatch):
        selection = Selection(kind="capability", name="claims.validate", payload={"claim_id": "C1"}, rationale="fits")
        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        update = await plan_node(_state("validate claim C1"))
        step = update["plan"].steps[0]
        assert step.agent == AgentName.CAPABILITY
        assert step.input_overrides == {
            "kind": "capability", "name": "claims.validate", "payload": {"claim_id": "C1"}, "edits_artifact_id": None,
            "connection_id": None,
        }

    async def test_workflow_selection_becomes_a_capability_step(self, monkeypatch):
        selection = Selection(kind="workflow", name="knowledge.investigation", payload={"question": "x"}, rationale="fits")
        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        update = await plan_node(_state("investigate this"))
        step = update["plan"].steps[0]
        assert step.agent == AgentName.CAPABILITY
        assert step.input_overrides["kind"] == "workflow"
        assert step.input_overrides["name"] == "knowledge.investigation"

    async def test_none_with_a_real_reply_matches_todays_none_behavior(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="Hi there!")
        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        update = await plan_node(_state("hello"))
        assert update["plan"].steps == []
        assert update["final_response"] == "Hi there!"

    async def test_none_with_no_reply_falls_through_to_the_fallback_plan(self, monkeypatch):
        """direct_reply=None is the signal that the selection call itself failed — must produce
        exactly _fallback_plan()'s shape, the one true "everything broke" safety net."""
        selection = Selection(kind="none", rationale="Capability selection failed (...)", direct_reply=None)
        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        update = await plan_node(_state("do something"))
        expected = _fallback_plan("do something")
        assert update["plan"].steps[0].agent == expected.steps[0].agent
        assert update["plan"].steps[0].goal == expected.steps[0].goal

    async def test_plan_selection_becomes_a_capability_step_carrying_plan_definition(self, monkeypatch):
        plan_definition = {"name": "adhoc_x", "version": "0.0.0", "steps": []}
        selection = Selection(
            kind="plan", payload={"claim_id": "C1"}, plan_definition=plan_definition, rationale="chain"
        )
        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        update = await plan_node(_state("find anomalies and report them"))
        step = update["plan"].steps[0]
        assert step.agent == AgentName.CAPABILITY
        assert step.input_overrides["kind"] == "plan"
        assert step.input_overrides["payload"] == {"claim_id": "C1"}
        assert step.input_overrides["plan_definition"] == plan_definition

    async def test_replan_context_is_forwarded_to_the_selector(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        async def fake_select(text, ctx, replan_context=None, **kwargs):
            captured["replan_context"] = replan_context
            return selection

        monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

        state = _state("try again")
        state["replan_context"] = "data.query_dhis2 failed: no connection"
        await plan_node(state)
        assert captured["replan_context"] == "data.query_dhis2 failed: no connection"

    async def test_missing_replan_context_forwards_none(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        async def fake_select(text, ctx, replan_context=None, **kwargs):
            captured["replan_context"] = replan_context
            return selection

        monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

        await plan_node(_state("hello"))  # no "replan_context" key at all, matching every pre-existing state fixture
        assert captured["replan_context"] is None

    async def test_recalled_context_is_forwarded_to_the_selector(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        async def fake_select(text, ctx, replan_context=None, **kwargs):
            captured["recalled_context"] = kwargs.get("recalled_context")
            return selection

        monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

        async def fake_recall(*, tenant_id, user_id, query, workspace_id=None):
            return "- (analysis) Revenue integrity analysis on claim CLM0657298413 found tariff gaps."

        monkeypatch.setattr("app.graph.nodes.planner.recall_memories", fake_recall)

        await plan_node(_state("continue yesterday's revenue analysis"))
        assert captured["recalled_context"] == "- (analysis) Revenue integrity analysis on claim CLM0657298413 found tariff gaps."

    async def test_recall_failure_degrades_to_none_not_a_crash(self, monkeypatch):
        """recall_memories already degrades internally (see app/memory/recall.py) — this pins
        that plan_node forwards whatever it returns without adding its own crash risk on top."""
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        async def fake_select(text, ctx, replan_context=None, **kwargs):
            captured["recalled_context"] = kwargs.get("recalled_context")
            return selection

        monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

        async def fake_recall(*, tenant_id, user_id, query, workspace_id=None):
            return None  # what a real failed/empty recall degrades to

        monkeypatch.setattr("app.graph.nodes.planner.recall_memories", fake_recall)

        await plan_node(_state("hello"))
        assert captured["recalled_context"] is None

    async def test_workspace_id_is_forwarded_to_recall_memories(self, monkeypatch):
        """Workspace Context (app/models/workspace.py) — plan_node must pass the conversation's
        real workspace_id through to recall_memories, not silently drop it."""
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        async def fake_recall(*, tenant_id, user_id, query, workspace_id=None):
            captured["workspace_id"] = workspace_id
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recall_memories", fake_recall)

        state = _state("continue that project")
        state["workspace_id"] = "11111111-1111-1111-1111-111111111111"
        await plan_node(state)
        assert captured["workspace_id"] == "11111111-1111-1111-1111-111111111111"

    async def test_missing_workspace_id_forwards_none(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        async def fake_recall(*, tenant_id, user_id, query, workspace_id=None):
            captured["workspace_id"] = workspace_id
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recall_memories", fake_recall)

        await plan_node(_state("hello"))  # no "workspace_id" key at all, matching every pre-existing state fixture
        assert captured["workspace_id"] is None

    async def test_target_artifact_id_is_forwarded_to_recent_artifact_context(self, monkeypatch):
        """Editable Artifacts (app/artifacts/context.py) — plan_node must pass the conversation's
        real target_artifact_id through to recent_artifact_context, not silently drop it."""
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        async def fake_recent_artifact(conversation_id, *, target_artifact_id=None):
            captured["conversation_id"] = conversation_id
            captured["target_artifact_id"] = target_artifact_id
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recent_artifact_context", fake_recent_artifact)

        state = _state("turn this into slides")
        state["target_artifact_id"] = "22222222-2222-2222-2222-222222222222"
        await plan_node(state)
        assert captured["conversation_id"] == "conv-1"
        assert captured["target_artifact_id"] == "22222222-2222-2222-2222-222222222222"

    async def test_missing_target_artifact_id_forwards_none(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        async def fake_recent_artifact(conversation_id, *, target_artifact_id=None):
            captured["target_artifact_id"] = target_artifact_id
            return None

        monkeypatch.setattr("app.graph.nodes.planner.recent_artifact_context", fake_recent_artifact)

        await plan_node(_state("hello"))  # no "target_artifact_id" key at all, matching every pre-existing state fixture
        assert captured["target_artifact_id"] is None

    async def test_recent_artifact_is_forwarded_to_the_selector(self, monkeypatch):
        selection = Selection(kind="none", rationale="just chatting", direct_reply="ok")
        captured = {}

        async def fake_select(text, ctx, replan_context=None, **kwargs):
            captured["recent_artifact"] = kwargs.get("recent_artifact")
            return selection

        monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

        async def fake_recent_artifact(conversation_id, *, target_artifact_id=None):
            return {"artifact_id": "art-1", "type": "document", "filename": "report.pdf"}

        monkeypatch.setattr("app.graph.nodes.planner.recent_artifact_context", fake_recent_artifact)

        await plan_node(_state("turn this into slides"))
        assert captured["recent_artifact"] == {"artifact_id": "art-1", "type": "document", "filename": "report.pdf"}

    async def test_edits_artifact_id_is_carried_into_the_plan_step_overrides(self, monkeypatch):
        """selection.edits_artifact_id must reach PlanStep.input_overrides — the only way
        capability_agent_node's _stamp_parent can ever see it."""
        selection = Selection(
            kind="capability", name="reporting.render", payload={"format": "pptx"},
            rationale="edit", edits_artifact_id="art-1",
        )
        monkeypatch.setattr(
            "app.graph.nodes.planner.select_capability_or_workflow",
            lambda text, ctx, replan_context=None, **kwargs: _async_return(selection),
        )

        update = await plan_node(_state("turn this into slides"))
        step = update["plan"].steps[0]
        assert step.input_overrides["edits_artifact_id"] == "art-1"

    async def test_wants_action_never_calls_the_selector(self, monkeypatch):
        def must_not_be_called(text, ctx):
            raise AssertionError("select_capability_or_workflow must not be called for an action turn")

        monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", must_not_be_called)

        update = await plan_node(_state("send this email", wants_action=True))
        assert update["plan"].steps[0].agent == AgentName.DATA  # placeholder value, action_agent dispatch ignores it


async def _async_return(value):
    return value
