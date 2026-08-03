"""ExecutionEngine — runs an ExecutionPlan through a fake CapabilityInvoker. Covers sequential and
parallel execution, output passing between steps, failure handling (fail-fast and
continue-on-error), retry (mutating steps excluded), and ApprovalRequired halting the run."""

import asyncio

import pytest

from shared.fabric.composition import ExecutionEngine, Planner, WorkflowDefinition, WorkflowExecutionContext, WorkflowStep
from shared.fabric.composition.engine import MAX_FOR_EACH_CONCURRENCY, MAX_FOR_EACH_ITEMS
from shared.fabric.contracts import ApprovalRequired, CapabilityError, CapabilityResult, ErrorInfo
from shared.tests.fabric.conftest_composition import FakeIntrospector, FakeInvoker, make_capability_context, make_descriptor


def _step(id_: str, capability: str = "test.step", **kwargs) -> WorkflowStep:
    return WorkflowStep(id=id_, capability=capability, **kwargs)


async def _plan_and_execute(definition, introspector, invoker, *, variables=None, roles=None):
    cap_ctx = make_capability_context(roles)
    plan = await Planner(introspector).plan(definition, cap_ctx)
    wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables=variables or {})
    return await ExecutionEngine(invoker).execute(plan, wf_ctx)


@pytest.mark.asyncio
class TestOutputPassing:
    async def test_var_placeholder_is_substituted_from_workflow_variables(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[_step("s1", "a.cap", input={"value": "$var.claim_id"})],
        )
        invoker = FakeInvoker()
        await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={"claim_id": "CLM1"})

        assert invoker.calls[0][1] == {"value": "CLM1"}

    async def test_steps_placeholder_pulls_from_a_prior_steps_output(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1", "s2"],
            steps=[
                _step("s1", "a.cap", input={"value": "$var.x"}),
                _step("s2", "b.cap", input={"value": "$steps.s1.value"}, depends_on=["s1"]),
            ],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(
            definition, FakeIntrospector(descriptors), invoker, variables={"x": "hello"}
        )
        assert result.success
        second_call_payload = invoker.calls[1][1]
        assert second_call_payload["value"] == "hello"

    async def test_nested_template_substitution_builds_a_row(self):
        """Proves the report-row shape the real example workflows depend on: a $steps. reference
        buried inside a list-of-dicts template."""
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("s1", "a.cap", input={"value": "$var.x"}),
                _step(
                    "s2", "b.cap",
                    input={"rows": [{"nested": {"deep": "$steps.s1.value"}}]},
                    depends_on=["s1"],
                ),
            ],
        )
        invoker = FakeInvoker()
        await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={"x": "abc"})
        _, payload, _ = invoker.calls[1]
        assert payload["rows"][0]["nested"]["deep"] == "abc"

    async def test_missing_dotted_path_resolves_to_none_not_a_crash(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("s1", "a.cap"),
                _step("s2", "b.cap", input={"value": "$steps.s1.nonexistent.path"}, depends_on=["s1"]),
            ],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert result.success
        assert invoker.calls[1][1]["value"] is None

    async def test_unsupplied_var_is_omitted_from_the_payload_not_passed_as_none(self):
        """A caller who never supplied an optional workflow variable must get an OMITTED key, not
        a literal None — so a downstream capability field with its own Pydantic default (e.g.
        `limit: int = Field(default=20, ...)`) actually gets that default instead of a hard
        validation error on an explicit None against a non-Optional type."""
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[_step("s1", "a.cap", input={"value": "$var.limit"})],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={})
        assert result.success
        assert "value" not in invoker.calls[0][1]

    async def test_var_explicitly_set_to_none_is_still_passed_through(self):
        """Distinguishes "unset" from "set to null" — a caller's real explicit None is a genuine
        intent and must not be collapsed into an omitted key."""
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[_step("s1", "a.cap", input={"value": "$var.limit"})],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(
            definition, FakeIntrospector(descriptors), invoker, variables={"limit": None}
        )
        assert result.success
        assert "value" in invoker.calls[0][1]
        assert invoker.calls[0][1]["value"] is None

    async def test_unsupplied_var_inside_a_list_resolves_to_none_not_dropped(self):
        """A list's positions are meaningful in a way a dict's keys are not — an unsupplied
        variable nested in a list must never shorten the list."""
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[_step("s1", "a.cap", input={"rows": ["$var.present", "$var.missing"]})],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(
            definition, FakeIntrospector(descriptors), invoker, variables={"present": "x"}
        )
        assert result.success
        assert invoker.calls[0][1]["rows"] == ["x", None]


@pytest.mark.asyncio
class TestScheduling:
    async def test_independent_steps_run_in_the_same_batch(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap"), _step("s2", "b.cap")],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert result.success
        assert {c[0] for c in invoker.calls} == {"a.cap", "b.cap"}

    async def test_every_step_shares_the_workflows_correlation_id(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap"), _step("s2", "b.cap", depends_on=["s1"])],
        )
        cap_ctx = make_capability_context()
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={})
        invoker = FakeInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)
        assert result.correlation_id == wf_ctx.correlation_id
        assert all(ev.correlation_id == wf_ctx.correlation_id for ev in result.evidence.values())


@pytest.mark.asyncio
class TestFailureHandling:
    async def test_fail_fast_halts_and_skips_dependents(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap"), _step("s2", "b.cap", depends_on=["s1"])],
        )
        invoker = FakeInvoker(fail_on={"a.cap"})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)

        assert not result.success
        assert result.halted_at == "s1"
        assert result.evidence["s2"].skipped
        assert "b.cap" not in {c[0] for c in invoker.calls}

    async def test_unrelated_batch_before_the_failure_still_completes(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap"), "c.cap": make_descriptor("c.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("s1", "a.cap"),
                _step("s2", "b.cap", depends_on=["s1"]),
                _step("s3", "c.cap"),  # independent, no dependency on the failing chain
            ],
        )
        invoker = FakeInvoker(fail_on={"a.cap"})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert result.evidence["s3"].success

    async def test_capability_error_is_treated_like_a_failed_result(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d", steps=[_step("s1", "a.cap")]
        )
        invoker = FakeInvoker(error_on={"a.cap"})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert not result.success
        assert result.halted_at == "s1"
        assert "blew up" in result.evidence["s1"].error

    async def test_continue_on_error_lets_the_workflow_finish(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("s1", "a.cap", continue_on_error=True),
                _step("s2", "b.cap"),  # independent step, must still run
            ],
        )
        invoker = FakeInvoker(fail_on={"a.cap"})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert result.halted_at is None
        assert not result.evidence["s1"].success
        assert result.evidence["s2"].success


@pytest.mark.asyncio
class TestApprovalHalts:
    async def test_approval_required_halts_and_skips_remaining_batches(self):
        descriptors = {"gated.cap": make_descriptor("gated.cap", requires_approval=True), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "gated.cap"), _step("s2", "b.cap", depends_on=["s1"])],
        )
        invoker = FakeInvoker(approval_on={"gated.cap"})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)

        assert not result.success
        assert result.halted_at == "s1"
        assert result.evidence["s1"].approval_required
        assert result.evidence["s2"].skipped
        assert "approval" in result.halt_message.lower()

    async def test_approval_halts_even_with_continue_on_error(self):
        """There is no policy that continues past an unresolved approval."""
        descriptors = {"gated.cap": make_descriptor("gated.cap", requires_approval=True)}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "gated.cap", continue_on_error=True)],
        )
        invoker = FakeInvoker(approval_on={"gated.cap"})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert result.halted_at == "s1"


@pytest.mark.asyncio
class TestRetry:
    async def test_non_mutating_step_retries_on_failure(self):
        from shared.fabric.composition import RetryPolicy

        descriptors = {"a.cap": make_descriptor("a.cap", mutating=False)}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", retry=RetryPolicy(max_attempts=3, backoff_seconds=0))],
        )
        invoker = FakeInvoker(fail_on={"a.cap"})
        await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert invoker.attempts["a.cap"] == 3

    async def test_mutating_step_never_retries_even_if_a_policy_is_declared(self):
        from shared.fabric.composition import RetryPolicy

        descriptors = {"a.cap": make_descriptor("a.cap", mutating=True)}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d", read_only=False,
            steps=[_step("s1", "a.cap", retry=RetryPolicy(max_attempts=3, backoff_seconds=0))],
        )
        invoker = FakeInvoker(fail_on={"a.cap"})
        await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert invoker.attempts["a.cap"] == 1

    async def test_retry_stops_once_a_step_succeeds(self):
        from shared.fabric.composition import RetryPolicy

        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", retry=RetryPolicy(max_attempts=5, backoff_seconds=0))],
        )
        invoker = FakeInvoker()
        await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert invoker.attempts["a.cap"] == 1


@pytest.mark.asyncio
class TestEvidenceAndComposition:
    async def test_confidence_is_read_from_a_real_output_field_only(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d", steps=[_step("s1", "a.cap")]
        )
        invoker = FakeInvoker(outputs={"a.cap": {"confidence_score": 0.42}})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert result.evidence["s1"].confidence == 0.42

    async def test_expected_outputs_projects_into_flat_output_without_dropping_raw_steps(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[_step("s1", "a.cap"), _step("s2", "b.cap")],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)
        assert set(result.output) == {"s1"}
        assert set(result.steps) == {"s1", "s2"}  # never lose provenance
        assert set(result.evidence) == {"s1", "s2"}

    async def test_input_and_output_hash_are_deterministic(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", input={"value": "$var.x"})],
        )
        result1 = await _plan_and_execute(definition, FakeIntrospector(descriptors), FakeInvoker(), variables={"x": "same"})
        result2 = await _plan_and_execute(definition, FakeIntrospector(descriptors), FakeInvoker(), variables={"x": "same"})
        assert result1.evidence["s1"].input_hash == result2.evidence["s1"].input_hash


class _PerItemInvoker:
    """For-Each Fan-Out's own local test double — FakeInvoker's fail_on/error_on/approval_on are
    keyed by capability NAME, not by which item a for-each step is currently processing, so
    per-item-varying behavior needs its own fake rather than stretching the shared one."""

    def __init__(self, *, fail_values: set[str] | None = None, error_values: set[str] | None = None) -> None:
        self.calls: list[dict] = []
        self._fail_values = fail_values or set()
        self._error_values = error_values or set()

    async def invoke(self, name, request, ctx, *, version=None) -> CapabilityResult:
        self.calls.append(dict(request.payload))
        value = request.payload.get("value")
        if value in self._error_values:
            raise CapabilityError(f"{value} blew up.")
        if value in self._fail_values:
            return CapabilityResult(
                success=False, capability=name, version="0.1.0",
                error=ErrorInfo(code="boom", message=f"{value} failed"),
                correlation_id=ctx.correlation_id,
            )
        return CapabilityResult(success=True, capability=name, version="0.1.0", output={"value": value}, correlation_id=ctx.correlation_id)


class _ConcurrencyTrackingInvoker:
    def __init__(self) -> None:
        self.current = 0
        self.peak = 0
        self._lock = asyncio.Lock()

    async def invoke(self, name, request, ctx, *, version=None) -> CapabilityResult:
        async with self._lock:
            self.current += 1
            self.peak = max(self.peak, self.current)
        await asyncio.sleep(0.01)
        async with self._lock:
            self.current -= 1
        return CapabilityResult(success=True, capability=name, version="0.1.0", output={}, correlation_id=ctx.correlation_id)


@pytest.mark.asyncio
class TestForEachExecution:
    """For-Each Fan-Out increment — generalizes revenue_integrity.portfolio_report's own
    hand-rolled asyncio.gather loop into the engine itself."""

    async def test_happy_path_runs_once_per_item_and_aggregates_in_order(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"})],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={"ids": ["a", "b", "c"]})

        assert result.success
        items_out = result.output["s1"]["items"]
        assert [row["item"] for row in items_out] == ["a", "b", "c"]
        assert all(row["error"] is None for row in items_out)
        assert result.output["s1"]["items_evaluated"] == 3
        assert result.output["s1"]["items_failed"] == 0
        assert [c[1]["value"] for c in invoker.calls] == ["a", "b", "c"]

    async def test_downstream_step_consumes_the_whole_aggregate_via_dotted_items(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"}),
                _step("s2", "b.cap", input={"data": "$steps.s1.items"}, depends_on=["s1"]),
            ],
        )
        invoker = FakeInvoker()
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={"ids": ["a", "b"]})

        assert result.success
        second_call_payload = invoker.calls[-1][1]
        assert len(second_call_payload["data"]) == 2
        assert {row["item"] for row in second_call_payload["data"]} == {"a", "b"}

    async def test_partial_item_failure_is_data_not_a_failed_step(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"})],
        )
        cap_ctx = make_capability_context()
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={"ids": ["good", "bad"]})
        invoker = _PerItemInvoker(fail_values={"bad"})
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success  # the step itself ran — a failed item is a failed row, not a failed step
        assert result.evidence["s1"].success
        assert "1/2 items failed" in result.evidence["s1"].error
        rows = {row["item"]: row for row in result.steps["s1"]["output"]["items"]}
        assert rows["good"]["error"] is None
        assert rows["bad"]["error"] == "bad failed"

    async def test_capability_error_per_item_is_also_data_not_a_failed_step(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"})],
        )
        cap_ctx = make_capability_context()
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={"ids": ["good", "boom"]})
        invoker = _PerItemInvoker(error_values={"boom"})
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        rows = {row["item"]: row for row in result.steps["s1"]["output"]["items"]}
        assert "blew up" in rows["boom"]["error"]

    async def test_non_list_source_fails_the_step_and_skips_downstream_without_raising(self):
        descriptors = {"a.cap": make_descriptor("a.cap"), "b.cap": make_descriptor("b.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"}),
                _step("s2", "b.cap", depends_on=["s1"]),
            ],
        )
        invoker = FakeInvoker()
        # "ids" resolves to a plain string, not a list — must degrade cleanly, never raise.
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={"ids": "not-a-list"})

        assert not result.success
        assert result.halted_at == "s1"
        assert "did not resolve to a list" in result.evidence["s1"].error
        assert result.evidence["s2"].skipped

    async def test_exceeding_max_items_fails_cleanly(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"})],
        )
        invoker = FakeInvoker()
        too_many = ["x"] * (MAX_FOR_EACH_ITEMS + 1)
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker, variables={"ids": too_many})

        assert not result.success
        assert f"exceeding the max of {MAX_FOR_EACH_ITEMS}" in result.evidence["s1"].error

    async def test_concurrency_is_genuinely_bounded(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"})],
        )
        cap_ctx = make_capability_context()
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        wf_ctx = WorkflowExecutionContext.from_capability_context(
            cap_ctx, variables={"ids": [str(i) for i in range(4 * MAX_FOR_EACH_CONCURRENCY)]}
        )
        invoker = _ConcurrencyTrackingInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        assert invoker.peak <= MAX_FOR_EACH_CONCURRENCY

    async def test_approval_required_for_one_item_halts_the_step(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"})],
        )

        class _ApprovalInvoker:
            async def invoke(self, name, request, ctx, *, version=None) -> CapabilityResult:
                if request.payload.get("value") == "needs_approval":
                    raise ApprovalRequired("nope.", capability=name)
                return CapabilityResult(success=True, capability=name, version="0.1.0", output={}, correlation_id=ctx.correlation_id)

        cap_ctx = make_capability_context()
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={"ids": ["ok", "needs_approval"]})
        result = await ExecutionEngine(_ApprovalInvoker()).execute(plan, wf_ctx)

        assert not result.success
        assert result.halted_at == "s1"
        assert result.evidence["s1"].approval_required
        assert "approval" in result.halt_message.lower()

    async def test_for_each_from_a_prior_steps_output(self):
        """for_each sourcing from $steps. (not just $var.) — a step that produces a list, consumed
        by a for-each step declared to depend on it."""
        descriptors = {"discover.cap": make_descriptor("discover.cap"), "a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            expected_outputs=["s1"],
            steps=[
                _step("discover", "discover.cap"),
                _step("s1", "a.cap", for_each="$steps.discover.ids", input={"value": "$item"}, depends_on=["discover"]),
            ],
        )
        invoker = FakeInvoker(outputs={"discover.cap": {"ids": ["x", "y"]}})
        result = await _plan_and_execute(definition, FakeIntrospector(descriptors), invoker)

        assert result.success
        assert [row["item"] for row in result.output["s1"]["items"]] == ["x", "y"]


@pytest.mark.asyncio
class TestPerStepConnectionId:
    """Multi-Connection Querying foundation: `WorkflowStep.connection_id` overrides the whole-run
    default for that one step — the real mechanism `research.compare_corpora` (two steps against
    two different document connections in one run) depends on. Untested territory before this
    increment (confirmed by search) — `step_context()` used to copy the SAME run-level
    connection_id into every step unconditionally."""

    async def test_step_without_connection_id_uses_the_run_level_default(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap")],
        )
        cap_ctx = make_capability_context()
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={}).model_copy(
            update={"connection_id": "run-default-conn"}
        )
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        invoker = FakeInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        assert invoker.connection_ids_by_step["s1"] == "run-default-conn"

    async def test_step_with_a_literal_connection_id_overrides_the_run_level_default(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", connection_id="literal-conn-id")],
        )
        cap_ctx = make_capability_context()
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={}).model_copy(
            update={"connection_id": "run-default-conn"}
        )
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        invoker = FakeInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        assert invoker.connection_ids_by_step["s1"] == "literal-conn-id"

    async def test_two_steps_target_two_different_connections_via_var_references(self):
        """The exact shape research.compare_corpora relies on: two independent steps, same batch,
        each resolving its OWN connection_id from a different workflow variable."""
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[
                _step("corpus_a", "a.cap", connection_id="$var.connection_id_a"),
                _step("corpus_b", "a.cap", connection_id="$var.connection_id_b"),
            ],
        )
        cap_ctx = make_capability_context()
        wf_ctx = WorkflowExecutionContext.from_capability_context(
            cap_ctx, variables={"connection_id_a": "conn-a", "connection_id_b": "conn-b"}
        )
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        invoker = FakeInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        assert invoker.connection_ids_by_step["corpus_a"] == "conn-a"
        assert invoker.connection_ids_by_step["corpus_b"] == "conn-b"

    async def test_var_reference_to_a_genuinely_unsupplied_variable_falls_back_to_the_default(self):
        """A missing connection_id override degrades to today's existing behavior (the run-level
        default) rather than crashing the step — same fail-safe posture as an unsupplied $var. in
        a step's own `input` dict."""
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", connection_id="$var.never_supplied")],
        )
        cap_ctx = make_capability_context()
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={}).model_copy(
            update={"connection_id": "run-default-conn"}
        )
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        invoker = FakeInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        assert invoker.connection_ids_by_step["s1"] == "run-default-conn"

    async def test_for_each_step_also_honors_its_own_connection_id(self):
        descriptors = {"a.cap": make_descriptor("a.cap")}
        definition = WorkflowDefinition(
            name="test.flow", version="0.1.0", title="t", description="d",
            steps=[_step("s1", "a.cap", for_each="$var.ids", input={"value": "$item"}, connection_id="for-each-conn")],
        )
        cap_ctx = make_capability_context()
        wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables={"ids": ["x", "y"]})
        plan = await Planner(FakeIntrospector(descriptors)).plan(definition, cap_ctx)
        invoker = FakeInvoker()
        result = await ExecutionEngine(invoker).execute(plan, wf_ctx)

        assert result.success
        assert invoker.connection_ids_by_step["s1"] == "for-each-conn"
