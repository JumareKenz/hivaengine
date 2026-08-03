"""Planner — validates a workflow against a live (fake) capability catalogue. Every failure mode
here corresponds to a real registry lookup through CapabilityIntrospector, never a guess: the
brief's "if a capability does not exist, the workflow must fail validation" requirement."""

import pytest

from shared.fabric.composition import Planner, WorkflowDefinition, WorkflowStep
from shared.fabric.composition.errors import InvalidWorkflowGraph, WorkflowValidationFailed
from shared.tests.fabric.conftest_composition import FakeIntrospector, make_capability_context, make_descriptor


def _step(id_: str, capability: str, **kwargs) -> WorkflowStep:
    return WorkflowStep(id=id_, capability=capability, **kwargs)


@pytest.mark.asyncio
class TestPlanner:
    async def test_plans_a_valid_workflow(self):
        descriptors = {"a.cap": make_descriptor("a.cap", required_roles=["org_admin"])}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            required_permissions=["org_admin"],
            steps=[_step("s1", "a.cap")],
        )
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, make_capability_context(["org_admin"]))

        assert plan.steps["s1"].descriptor.name == "a.cap"
        assert plan.batches == [["s1"]]

    async def test_unknown_capability_fails_validation(self):
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "ghost.cap")],
        )
        with pytest.raises(WorkflowValidationFailed, match="could not be resolved"):
            await Planner(FakeIntrospector({})).plan(definition, make_capability_context())

    async def test_unauthorized_caller_fails_validation(self):
        descriptors = {"a.cap": make_descriptor("a.cap", required_roles=["org_admin"])}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            required_permissions=["org_admin"],
            steps=[_step("s1", "a.cap")],
        )
        with pytest.raises(WorkflowValidationFailed, match="could not be resolved"):
            await Planner(FakeIntrospector(descriptors)).plan(definition, make_capability_context(["org_viewer"]))

    async def test_disabled_capability_fails_validation(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d", steps=[_step("s1", "a.cap")]
        )
        introspector = FakeIntrospector(descriptors, disabled={"a.cap"})
        with pytest.raises(WorkflowValidationFailed, match="administratively disabled"):
            await Planner(introspector).plan(definition, make_capability_context())

    async def test_read_only_workflow_rejects_a_mutating_step(self):
        descriptors = {"a.cap": make_descriptor("a.cap", mutating=True)}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            read_only=True, steps=[_step("s1", "a.cap")],
        )
        with pytest.raises(WorkflowValidationFailed, match="mutates state"):
            await Planner(FakeIntrospector(descriptors)).plan(definition, make_capability_context())

    async def test_required_permissions_mismatch_fails_loudly(self):
        """The declaration must never silently drift from what the steps actually require —
        same reasoning as CapabilityRegistry.validate_dependencies()."""
        descriptors = {"a.cap": make_descriptor("a.cap", required_roles=["org_admin"])}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            required_permissions=[],  # wrong: a.cap actually needs org_admin
            steps=[_step("s1", "a.cap")],
        )
        with pytest.raises(WorkflowValidationFailed, match="declares required_permissions"):
            await Planner(FakeIntrospector(descriptors)).plan(definition, make_capability_context())

    async def test_invalid_graph_still_raised_by_planner(self):
        """The Planner builds a WorkflowGraph internally — a structurally broken workflow fails
        before any capability lookup happens."""
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", depends_on=["s1"])],
        )
        with pytest.raises(InvalidWorkflowGraph):
            await Planner(FakeIntrospector({})).plan(definition, make_capability_context())
