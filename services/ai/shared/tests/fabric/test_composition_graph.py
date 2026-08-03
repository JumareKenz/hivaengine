"""WorkflowGraph — structural validation (dangling depends_on, undeclared $steps. data
dependencies, cycles) and topological batching. Same DFS-cycle-detection shape as
CapabilityRegistry.validate_dependencies(); these tests mirror shared/tests/fabric/
test_dependency_validation.py's spirit for the workflow-step-id graph instead of the
capability-name graph."""

import pytest

from shared.fabric.composition import WorkflowDefinition, WorkflowGraph, WorkflowStep
from shared.fabric.composition.errors import InvalidWorkflowGraph


def _step(id_: str, **kwargs) -> WorkflowStep:
    kwargs.setdefault("capability", "test.step")
    return WorkflowStep(id=id_, **kwargs)


def _flow(*steps: WorkflowStep) -> WorkflowDefinition:
    return WorkflowDefinition(name="test.flow", version="0.1.0", title="t", description="d", steps=list(steps))


class TestStructuralValidation:
    def test_dangling_depends_on_is_rejected(self):
        definition = _flow(_step("a", depends_on=["ghost"]))
        with pytest.raises(InvalidWorkflowGraph, match="not a step in this workflow"):
            WorkflowGraph(definition)

    def test_undeclared_steps_reference_is_rejected(self):
        """A step reading $steps.a... without declaring `a` in depends_on is a graph error, not
        merely a runtime surprise — the data dependency and the scheduling dependency must never
        be able to disagree."""
        definition = _flow(
            _step("a"),
            _step("b", input={"value": "$steps.a.value"}),  # no depends_on=["a"]
        )
        with pytest.raises(InvalidWorkflowGraph, match="without declaring it in depends_on"):
            WorkflowGraph(definition)

    def test_nested_steps_reference_is_still_caught(self):
        """The scan recurses through dicts and lists — a placeholder buried inside a templated
        list-of-dicts payload (the real report-row shape) must be caught exactly like a top-level
        one."""
        definition = _flow(
            _step("a"),
            _step("b", input={"rows": [{"nested": {"deep": "$steps.a.value"}}]}),
        )
        with pytest.raises(InvalidWorkflowGraph, match="without declaring it in depends_on"):
            WorkflowGraph(definition)

    def test_direct_self_cycle_is_rejected(self):
        definition = _flow(_step("a", depends_on=["a"]))
        with pytest.raises(InvalidWorkflowGraph, match="Dependency cycle"):
            WorkflowGraph(definition)

    def test_indirect_cycle_is_rejected(self):
        definition = _flow(
            _step("a", depends_on=["c"]),
            _step("b", depends_on=["a"]),
            _step("c", depends_on=["b"]),
        )
        with pytest.raises(InvalidWorkflowGraph, match="Dependency cycle"):
            WorkflowGraph(definition)

    def test_valid_graph_constructs_without_error(self):
        definition = _flow(
            _step("a"),
            _step("b", input={"value": "$steps.a.value"}, depends_on=["a"]),
        )
        WorkflowGraph(definition)  # must not raise


class TestForEachValidation:
    """For-Each Fan-Out increment's two new structural checks — same "fail here, not at 3am on
    first use" posture as every other check WorkflowGraph already runs."""

    def test_dangling_for_each_steps_reference_is_rejected(self):
        definition = _flow(
            _step("a"),
            _step("b", for_each="$steps.a", input={"claim_id": "$item"}),  # no depends_on=["a"]
        )
        with pytest.raises(InvalidWorkflowGraph, match="without declaring it in depends_on"):
            WorkflowGraph(definition)

    def test_for_each_from_var_needs_no_depends_on(self):
        """$var. sources aren't a step dependency at all — same as any other $var. reference
        elsewhere in a step's input."""
        definition = _flow(_step("a", for_each="$var.claim_ids", input={"claim_id": "$item"}))
        WorkflowGraph(definition)  # must not raise

    def test_valid_for_each_from_steps_passes(self):
        definition = _flow(
            _step("a"),
            _step("b", for_each="$steps.a.ids", input={"claim_id": "$item"}, depends_on=["a"]),
        )
        WorkflowGraph(definition)  # must not raise

    def test_item_placeholder_without_for_each_is_rejected(self):
        definition = _flow(_step("a", input={"claim_id": "$item"}))
        with pytest.raises(InvalidWorkflowGraph, match=r"\$item"):
            WorkflowGraph(definition)

    def test_nested_item_placeholder_without_for_each_is_still_caught(self):
        definition = _flow(_step("a", input={"rows": [{"nested": {"deep": "$item.field"}}]}))
        with pytest.raises(InvalidWorkflowGraph, match=r"\$item"):
            WorkflowGraph(definition)

    def test_item_placeholder_with_for_each_is_allowed(self):
        definition = _flow(_step("a", for_each="$var.ids", input={"claim_id": "$item", "note": "$item.detail"}))
        WorkflowGraph(definition)  # must not raise


class TestBatching:
    def test_independent_steps_share_a_batch(self):
        definition = _flow(_step("a"), _step("b"))
        assert WorkflowGraph(definition).batches() == [["a", "b"]]

    def test_linear_chain_is_one_step_per_batch(self):
        definition = _flow(_step("a"), _step("b", depends_on=["a"]), _step("c", depends_on=["b"]))
        assert WorkflowGraph(definition).batches() == [["a"], ["b"], ["c"]]

    def test_diamond_shape_batches_correctly(self):
        definition = _flow(
            _step("a"),
            _step("b", depends_on=["a"]),
            _step("c", depends_on=["a"]),
            _step("d", depends_on=["b", "c"]),
        )
        assert WorkflowGraph(definition).batches() == [["a"], ["b", "c"], ["d"]]

    def test_step_lookup(self):
        definition = _flow(_step("a"))
        graph = WorkflowGraph(definition)
        assert graph.step("a").id == "a"
        assert graph.definition is definition
