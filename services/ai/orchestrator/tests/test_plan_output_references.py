"""
Plan-time validation of `$steps.<id>.<field>` references against the producing capability's real
output model, plus the runtime message that explains a for-each source that resolved to nothing.

The failure this locks down, reproduced on two unrelated questions (2026-08-10, 2026-08-11): the
selection model composed `data.query_uploads` -> for_each `$steps.q.rows` ->
`data.resolve_provider_names`. That capability returns `data`, not `rows`. `_resolve_dotted`'s
documented "a typo'd path yields an empty field, not a crash" contract turned the bad reference
into `None`, and the plan died two layers later as `for_each source '$steps.q.rows' did not resolve
to a list (got NoneType)` — a message naming the symptom and not the cause.

The replan therefore had nothing to correct, guessed a different wrong field, and the turn ended by
asking the user which column held the clinician identifiers: a column the plan had just queried. A
wrong field name became an unanswerable question.

That contract is correct for a hand-authored workflow, where a human reads the output model and
review catches a typo. It is wrong for a plan an LLM composes at runtime from capability
descriptions, where guessing a plausible field name is the expected failure mode.
"""

import pytest
from pydantic import BaseModel

from app.graph.nodes._capability_selection import _build_plan_selection
from shared.fabric.composition import WorkflowStep
from shared.fabric.composition.engine import describe_step_path
from shared.fabric.contracts import CapabilityDescriptor, CapabilityPermissions


class _QueryOut(BaseModel):
    answer: str = ""
    data: list[dict] = []
    row_count: int = 0


class _ResolveIn(BaseModel):
    tokens: list[str] = []


class _Undeclared(BaseModel):
    """A capability that declares no output fields — nothing to validate a reference against."""


def _descriptor(name: str, output_model: type[BaseModel]) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        name=name, version="1.0.0", title=name, description="t", category="data",
        permissions=CapabilityPermissions(), owner="test",
        input_model=_ResolveIn, output_model=output_model,
    )


def _capabilities():
    return [
        _descriptor("data.query_uploads", _QueryOut),
        _descriptor("data.resolve_provider_names", _Undeclared),
    ]


def _plan(for_each: str | None = None, resolve_input: dict | None = None) -> dict:
    return {
        "kind": "plan",
        "steps": [
            {"id": "q", "capability": "data.query_uploads", "input": {"question": "top 3"}},
            {
                "id": "resolve",
                "capability": "data.resolve_provider_names",
                "input": resolve_input if resolve_input is not None else {"tokens": "$steps.q.data"},
                "for_each": for_each,
                "depends_on": ["q"],
            },
        ],
        "payload": {},
        "rationale": "test",
    }


class TestPlanTimeValidation:
    def test_the_exact_live_plan_is_rejected(self):
        with pytest.raises(ValueError) as raised:
            _build_plan_selection(_plan(for_each="$steps.q.rows"), _capabilities())
        message = str(raised.value)
        assert "rows" in message
        # The retry can only be informed if the real field names are in the message.
        assert "data" in message and "row_count" in message

    def test_a_correct_reference_is_accepted(self):
        selection = _build_plan_selection(_plan(for_each="$steps.q.data"), _capabilities())
        assert selection.kind == "plan"

    def test_a_bad_reference_inside_a_nested_input_is_caught(self):
        """References hide inside dicts and lists, not only in `for_each`."""
        with pytest.raises(ValueError, match="nope"):
            _build_plan_selection(
                _plan(resolve_input={"wrapper": [{"tokens": "$steps.q.nope"}]}), _capabilities()
            )

    def test_a_whole_output_reference_is_always_valid(self):
        selection = _build_plan_selection(_plan(for_each="$steps.q"), _capabilities())
        assert selection.kind == "plan"

    def test_a_dangling_step_reference_is_rejected_by_the_graph_first(self):
        """`WorkflowGraph` already catches this and words it better, naming the missing
        `depends_on`. Asserted so the two validators' division of labour stays visible: this one
        owns FIELD names, the graph owns STEP wiring."""
        from shared.fabric.composition.errors import InvalidWorkflowGraph

        with pytest.raises(InvalidWorkflowGraph, match="ghost"):
            _build_plan_selection(_plan(for_each="$steps.ghost.data"), _capabilities())

    def test_the_field_check_still_backstops_an_unknown_step_id(self):
        from app.graph.nodes._capability_selection import _validate_step_output_references

        steps = [WorkflowStep(id="a", capability="data.query_uploads",
                              input={"x": "$steps.ghost.data"})]
        with pytest.raises(ValueError, match="no step 'ghost' exists"):
            _validate_step_output_references(steps, {})

    def test_a_capability_declaring_no_output_fields_is_not_second_guessed(self):
        """Division of labour is preserved: nothing declared means nothing to check against, and an
        unknown capability NAME stays `Planner.plan()`'s to reject at execution time."""
        plan = {
            "kind": "plan",
            "steps": [
                {"id": "a", "capability": "data.resolve_provider_names", "input": {}},
                {"id": "b", "capability": "data.query_uploads",
                 "input": {"q": "$steps.a.anything_at_all"}, "depends_on": ["a"]},
            ],
            "payload": {}, "rationale": "t",
        }
        assert _build_plan_selection(plan, _capabilities()).kind == "plan"

    def test_an_unregistered_capability_is_still_left_to_the_planner(self):
        plan = {
            "kind": "plan",
            "steps": [
                {"id": "a", "capability": "totally.invented", "input": {}},
                {"id": "b", "capability": "data.query_uploads",
                 "input": {"q": "$steps.a.whatever"}, "depends_on": ["a"]},
            ],
            "payload": {}, "rationale": "t",
        }
        assert _build_plan_selection(plan, _capabilities()).kind == "plan"


class TestRuntimeExplanation:
    """Belt and braces: if a bad reference ever reaches execution, the failure must still say why."""

    def test_a_missing_field_is_named_along_with_the_real_ones(self):
        detail = describe_step_path({"answer": "x", "data": [], "row_count": 0}, "rows")
        assert "no field 'rows'" in detail
        assert "answer, data, row_count" in detail

    def test_a_present_field_explains_nothing(self):
        assert describe_step_path({"data": []}, "data") is None

    def test_a_null_field_is_distinguished_from_a_missing_one(self):
        """The distinction the old `None` collapsed: present-but-null is a data problem, absent is
        a wiring problem, and they need different fixes."""
        assert describe_step_path({"data": None}, "data") is None
        assert describe_step_path({"data": None}, "missing") is not None

    def test_walking_into_a_non_object_is_explained(self):
        detail = describe_step_path({"answer": "text"}, "answer.deeper")
        assert "answer" in detail and "not an object" in detail

    def test_a_step_that_produced_nothing_is_explained(self):
        detail = describe_step_path(None, "rows")
        assert detail is not None and "rows" in detail


class TestForEachStepOutputs:
    """A for-each step emits the engine's aggregate wrapper, not its capability's output model.

    Missing this would have made the fix worse than the bug: `$steps.<id>.items` is the documented
    way to consume a fan-out and is exactly what the registered `insight.compare_datasets` workflow
    reads, so validating it against the capability's own fields would have rejected a shipped,
    working workflow.
    """

    def _fanout_plan(self, downstream_ref: str) -> dict:
        return {
            "kind": "plan",
            "steps": [
                {"id": "each", "capability": "data.query_uploads", "for_each": "$var.ids",
                 "input": {"question": "$item"}},
                {"id": "after", "capability": "data.resolve_provider_names",
                 "input": {"tokens": downstream_ref}, "depends_on": ["each"]},
            ],
            "payload": {"ids": ["a", "b"]}, "rationale": "t",
        }

    def test_reading_items_from_a_for_each_step_is_valid(self):
        assert _build_plan_selection(self._fanout_plan("$steps.each.items"), _capabilities()).kind == "plan"

    def test_reading_the_capabilitys_own_field_from_a_for_each_step_is_rejected(self):
        """`data` is a real field of `data.query_uploads`, but a fanned-out step never exposes it —
        the per-item outputs are nested inside `items`."""
        with pytest.raises(ValueError, match="for-each step"):
            _build_plan_selection(self._fanout_plan("$steps.each.data"), _capabilities())

    def test_the_counters_are_readable_too(self):
        assert _build_plan_selection(
            self._fanout_plan("$steps.each.items_failed"), _capabilities()
        ).kind == "plan"

    def test_the_declared_fields_match_what_the_engine_really_emits(self):
        """Guard against the two definitions drifting apart: this module mirrors the engine's
        wrapper keys rather than importing them, so a change there must fail here."""
        import inspect

        from app.graph.nodes._capability_selection import _FOR_EACH_OUTPUT_FIELDS
        from shared.fabric.composition import engine

        source = inspect.getsource(engine._ForEachRunner) if hasattr(engine, "_ForEachRunner") \
            else inspect.getsource(engine)
        for field in _FOR_EACH_OUTPUT_FIELDS:
            assert f'"{field}"' in source, f"engine no longer emits {field!r}"


class TestOneCorrectionRoundTrip:
    """Validation alone made the user experience worse, not better.

    Catching `$steps.q.rows` at plan time removed the wasted execution and the nonsense follow-up
    question, but a rejected plan fell through to the generic fallback — so the user went from a
    confusing question to "Something went wrong reaching the connected data source". The error text
    already says which fields exist; the model that wrote the plan is the one that can act on it.
    """

    class _Response:
        def __init__(self, content):
            self.content = content
            self.usage = type("U", (), {
                "provider": "test", "model": "test", "prompt_tokens": 1,
                "completion_tokens": 1, "total_tokens": 2, "latency_ms": 1,
            })()

    class _Router:
        def __init__(self, reply):
            self.reply = reply
            self.calls = []

        async def chat_with_usage(self, messages, **kwargs):
            self.calls.append(messages)
            return TestOneCorrectionRoundTrip._Response(__import__("json").dumps(self.reply))

    async def _run(self, bad, corrected):
        from app.graph.nodes._capability_selection import _plan_with_one_correction

        router = self._Router(corrected)
        selection, usage = await _plan_with_one_correction(
            bad, _capabilities(), router=router, messages=[{"role": "system", "content": "sys"}]
        )
        return selection, usage, router

    @pytest.mark.asyncio
    async def test_a_valid_plan_never_costs_a_second_call(self):
        selection, usage, router = await self._run(_plan(for_each="$steps.q.data"), {})
        assert selection.kind == "plan"
        assert usage is None
        assert router.calls == []

    @pytest.mark.asyncio
    async def test_an_invalid_plan_is_corrected_and_accepted(self):
        selection, usage, router = await self._run(
            _plan(for_each="$steps.q.rows"), _plan(for_each="$steps.q.data")
        )
        assert selection.kind == "plan"
        assert usage["purpose"] == "selection_plan_correction"
        assert len(router.calls) == 1

    @pytest.mark.asyncio
    async def test_the_model_is_told_which_fields_actually_exist(self):
        """A retry that isn't shown the real field names is just another guess."""
        _, _, router = await self._run(
            _plan(for_each="$steps.q.rows"), _plan(for_each="$steps.q.data")
        )
        correction = router.calls[0][-1]["content"]
        assert "rows" in correction
        assert "data" in correction and "row_count" in correction
        assert "do not invent a field" in correction

    @pytest.mark.asyncio
    async def test_a_still_invalid_correction_is_still_refused(self):
        """The retry is not a way around the check — one more chance, on identical terms."""
        with pytest.raises(ValueError):
            await self._run(_plan(for_each="$steps.q.rows"), _plan(for_each="$steps.q.nonsense"))

    @pytest.mark.asyncio
    async def test_the_model_may_abandon_the_plan_entirely(self):
        """"Choose a different approach instead of guessing" has to be a real option."""
        selection, usage, _ = await self._run(
            _plan(for_each="$steps.q.rows"),
            {"kind": "capability", "name": "data.query_uploads", "rationale": "simpler"},
        )
        assert selection.kind == "capability"
        assert usage is not None
