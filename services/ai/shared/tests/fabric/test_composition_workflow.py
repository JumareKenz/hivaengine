"""WorkflowDefinition/WorkflowStep — the declarative shape itself: round-tripping, and the basic
sanity checks that don't need a graph or a live registry (duplicate step ids, unknown
expected_outputs)."""

import pytest
from pydantic import ValidationError

from shared.fabric.composition import RetryPolicy, WorkflowDefinition, WorkflowStep


def _step(id_: str, **kwargs) -> WorkflowStep:
    return WorkflowStep(id=id_, capability="test.step", **kwargs)


class TestWorkflowStep:
    def test_defaults(self):
        step = _step("a")
        assert step.input == {}
        assert step.depends_on == []
        assert step.retry is None
        assert step.continue_on_error is False

    def test_retry_policy_bounds(self):
        with pytest.raises(ValidationError):
            RetryPolicy(max_attempts=0)
        with pytest.raises(ValidationError):
            RetryPolicy(max_attempts=6)
        assert RetryPolicy(max_attempts=3).max_attempts == 3

    def test_step_id_must_be_lowercase_snake(self):
        with pytest.raises(ValidationError):
            _step("Not-Valid")

    def test_capability_name_must_be_dotted_lowercase(self):
        with pytest.raises(ValidationError):
            WorkflowStep(id="a", capability="NotValid")

    def test_for_each_defaults_to_none(self):
        assert _step("a").for_each is None

    def test_for_each_accepts_var_prefix(self):
        assert _step("a", for_each="$var.claim_ids").for_each == "$var.claim_ids"

    def test_for_each_accepts_steps_prefix(self):
        assert _step("a", for_each="$steps.discover.ids").for_each == "$steps.discover.ids"

    def test_for_each_rejects_an_unknown_prefix(self):
        with pytest.raises(ValidationError, match="for_each must start with"):
            _step("a", for_each="claim_ids")

    def test_connection_id_defaults_to_none(self):
        assert _step("a").connection_id is None

    def test_connection_id_accepts_a_literal_value(self):
        assert _step("a", connection_id="11111111-1111-1111-1111-111111111111").connection_id == (
            "11111111-1111-1111-1111-111111111111"
        )

    def test_connection_id_accepts_a_var_reference(self):
        assert _step("a", connection_id="$var.connection_id_a").connection_id == "$var.connection_id_a"


class TestWorkflowDefinition:
    def test_round_trips_through_model_dump_and_validate(self):
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("a"), _step("b", depends_on=["a"])],
            expected_outputs=["a", "b"],
        )
        restored = WorkflowDefinition.model_validate(definition.model_dump())
        assert restored == definition

    def test_qualified_name(self):
        definition = WorkflowDefinition(
            name="test.flow", version="1.2.3", title="t", description="d", steps=[_step("a")]
        )
        assert definition.qualified_name == "test.flow@1.2.3"

    def test_rejects_duplicate_step_ids(self):
        with pytest.raises(ValidationError, match="Duplicate step ids"):
            WorkflowDefinition(
                name="test.flow", version="0.1.0", title="t", description="d",
                steps=[_step("a"), _step("a")],
            )

    def test_rejects_unknown_expected_outputs(self):
        with pytest.raises(ValidationError, match="expected_outputs references unknown step ids"):
            WorkflowDefinition(
                name="test.flow", version="0.1.0", title="t", description="d",
                steps=[_step("a")], expected_outputs=["nope"],
            )

    def test_requires_at_least_one_step(self):
        with pytest.raises(ValidationError):
            WorkflowDefinition(name="test.flow", version="0.1.0", title="t", description="d", steps=[])

    def test_is_frozen(self):
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d", steps=[_step("a")]
        )
        with pytest.raises(ValidationError):
            definition.name = "other"
