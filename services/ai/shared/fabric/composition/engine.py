"""
Execution Engine — runs an `ExecutionPlan` batch by batch through the injected
`CapabilityInvoker` (shared/fabric/ports/invoker.py), the same port every composite capability in
this codebase already uses to call other capabilities. Nothing here talks to a registry, an audit
sink, or a lifecycle store directly — `CapabilityInvoker`'s contract (ADR-008) guarantees every
inner call is authorized, lifecycle-checked, audited and published exactly like a top-level
invocation, so the engine adds zero governance logic of its own; it only decides *what* to call,
*in what order*, and *what to do when a step fails*.

`ApprovalRequired` halts the run rather than being caught and continued past — ADR-005's fail-
closed stance, extended rather than duplicated: the engine has no approval mechanism of its own,
same as the capability API. Every step in a later, unreached batch is recorded as skipped
evidence, never silently dropped.
"""

import asyncio
import contextlib
import time
from typing import Any

from shared.fabric.composition.composer import ResultComposer, WorkflowResult
from shared.fabric.composition.context import WorkflowExecutionContext
from shared.fabric.composition.evidence import StepEvidence, build_evidence, hash_value, skipped_evidence
from shared.fabric.composition.plan import ExecutionPlan, PlannedStep
from shared.fabric.composition.workflow import ITEM_PREFIX, STEP_PREFIX, VAR_PREFIX, WorkflowDefinition
from shared.fabric.contracts import ApprovalRequired, CapabilityError, CapabilityRequest, CapabilityResult
from shared.fabric.ports import CapabilityInvoker

MAX_FOR_EACH_ITEMS = 50
"""Matches `hiva_revenue_integrity`'s own already-proven `MAX_CLAIM_IDS` bound — this primitive
generalizes that capability's hand-rolled fan-out loop, so it reuses the same numbers rather than
inventing new ones."""
MAX_FOR_EACH_CONCURRENCY = 5
"""Matches `hiva_revenue_integrity`'s own `MAX_CONCURRENT_CLAIM_ASSESSMENTS` bound, same reasoning."""


_MISSING = object()
"""Sentinel distinguishing "this $var. name is genuinely absent from variables" from "it's present
and explicitly None" — `dict.get(name)` collapses both to `None`, which would otherwise make
`_substitute`'s dict-branch pass a literal `None` for a variable the caller never supplied at all.
Only `_resolve_placeholder`'s `$var.` branch ever produces this; `$steps.` resolution is untouched
(see `_resolve_dotted`'s own docstring — a typo'd step path staying `None` is a different, already-
tested contract from "an optional workflow variable wasn't supplied")."""


def _resolve_dotted(source: dict[str, Any] | None, path: str) -> Any:
    """`path` is `field.subfield...` (the leading step id already stripped by the caller). Walks
    nested dicts, returning None if any segment is missing — a workflow author who typos a path
    gets an empty field, not a crash. A genuinely required field coming back empty is caught
    downstream, by the host's own validation of the step's input against its input_model."""
    current: Any = source
    for segment in path.split("."):
        if not isinstance(current, dict) or segment not in current:
            return None
        current = current[segment]
    return current


def describe_step_path(source: dict[str, Any] | None, path: str) -> str | None:
    """Why a `$steps.` path yielded nothing, in words a reader (or a replanning model) can act on.

    `_resolve_dotted` collapses "field absent" and "field present and null" into None, which is
    the right contract for a hand-written workflow but leaves a for-each failure saying only "got
    NoneType". Live, that cost a whole turn: a plan read `$steps.q.rows` from a capability whose
    field is `data`, and neither the error nor the retry ever mentioned that `rows` does not exist.

    Returns None when the path resolves fine, so callers can append it only when there is
    something to say.
    """
    current: Any = source
    walked: list[str] = []
    for segment in path.split("."):
        if not isinstance(current, dict):
            where = ".".join(walked) or "the step output"
            return f"{where} is {type(current).__name__}, not an object with a {segment!r} field"
        if segment not in current:
            where = ".".join(walked) or "the step output"
            available = ", ".join(sorted(current)) or "no fields at all"
            return f"{where} has no field {segment!r} — available: {available}"
        walked.append(segment)
        current = current[segment]
    return None


def _resolve_placeholder(
    value: str, *, variables: dict[str, Any], raw_outputs: dict[str, dict[str, Any] | None]
) -> Any:
    """Resolves one bare `"$var."`/`"$steps."` placeholder string to its real value — the single
    place both `_substitute` (a value inside a step's `input` template) and for-each source
    resolution (`ExecutionEngine._run_for_each_step`, resolving `step.for_each` itself) go, so the
    two can never diverge on what a placeholder means. Callers only call this once they've already
    confirmed `value` starts with one of the two prefixes.

    A `$var.` name genuinely absent from `variables` resolves to `_MISSING`, not `None` — see that
    sentinel's own docstring. `for_each` source resolution (which calls this directly, not through
    `_substitute`) still fails correctly on `_MISSING`: it isn't a `list`, so the existing
    not-a-list handling in `_run_for_each_step` applies unchanged."""
    if value.startswith(VAR_PREFIX):
        return variables.get(value[len(VAR_PREFIX):], _MISSING)
    path = value[len(STEP_PREFIX):]
    step_id, _, rest = path.partition(".")
    source = raw_outputs.get(step_id)
    return _resolve_dotted(source, rest) if rest else source


def _resolve_step_connection_id(
    step_connection_id: str | None,
    *,
    variables: dict[str, Any],
    raw_outputs: dict[str, dict[str, Any] | None],
) -> str | None:
    """Resolves `WorkflowStep.connection_id` to the real value `step_context`'s
    `connection_id_override` needs — `None` means "no override" throughout: an unset field, a
    `$var.` reference to a genuinely unsupplied variable (resolves to `_MISSING`, same sentinel
    `_substitute` treats as "use the callee's own default" elsewhere), or a placeholder that
    resolved to something that isn't a plain string all fall back to the run-level default rather
    than crashing the step — a missing connection override degrades to today's existing behavior,
    it doesn't fail closed the way a missing required capability input would."""
    if step_connection_id is None:
        return None
    if step_connection_id.startswith(VAR_PREFIX) or step_connection_id.startswith(STEP_PREFIX):
        resolved = _resolve_placeholder(step_connection_id, variables=variables, raw_outputs=raw_outputs)
        return resolved if isinstance(resolved, str) else None
    return step_connection_id


def _substitute(
    value: Any,
    *,
    variables: dict[str, Any],
    raw_outputs: dict[str, dict[str, Any] | None],
    item: Any = None,
) -> Any:
    """Recursively replaces `$var.`, `$steps.`, and (only inside a for-each step's own fan-out)
    `$item` placeholders anywhere in `value` — see workflow.py's module docstring for all three
    forms. Anything else, including a string that isn't a whole placeholder, passes through
    unchanged: no partial/templated string interpolation, which would be exactly the expression
    language the brief prohibits. `item=None` (every call site before for-each existed) makes
    `$item` resolve to `None` — structurally unreachable in practice, since `WorkflowGraph`
    already refuses to construct a step that uses `$item` without `for_each` set.

    A dict value resolving to `_MISSING` (an unsupplied `$var.` reference) is DROPPED from the
    built dict entirely, rather than assigned `None` — so a downstream capability whose input
    field has its own Pydantic default (e.g. `limit: int = Field(default=20, ...)`) actually gets
    that default instead of a hard validation error on an explicit `None` against a non-Optional
    type. Inside a list, `_MISSING` becomes `None` instead — a list's positions are meaningful in
    a way a dict's keys are not, so an item is never silently dropped."""
    if isinstance(value, str):
        if value == ITEM_PREFIX:
            return item
        if value.startswith(ITEM_PREFIX + "."):
            return _resolve_dotted(item if isinstance(item, dict) else None, value[len(ITEM_PREFIX) + 1:])
        if value.startswith(VAR_PREFIX) or value.startswith(STEP_PREFIX):
            return _resolve_placeholder(value, variables=variables, raw_outputs=raw_outputs)
        return value
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            resolved = _substitute(v, variables=variables, raw_outputs=raw_outputs, item=item)
            if resolved is _MISSING:
                continue
            result[k] = resolved
        return result
    if isinstance(value, list):
        resolved_items = [_substitute(v, variables=variables, raw_outputs=raw_outputs, item=item) for v in value]
        return [None if v is _MISSING else v for v in resolved_items]
    return value


class ExecutionEngine:
    def __init__(self, invoker: CapabilityInvoker, *, max_concurrency: int | None = None) -> None:
        self._invoker = invoker
        self._semaphore = asyncio.Semaphore(max_concurrency) if max_concurrency else None

    def _guard(self) -> contextlib.AbstractAsyncContextManager:
        return self._semaphore if self._semaphore is not None else contextlib.nullcontext()

    async def execute(self, plan: ExecutionPlan, ctx: WorkflowExecutionContext) -> WorkflowResult:
        definition = plan.definition
        raw_outputs: dict[str, dict[str, Any] | None] = {}
        evidence: dict[str, StepEvidence] = {}
        results: dict[str, CapabilityResult] = {}
        status: dict[str, str] = {}  # step_id -> "done" | "failed" | "skipped"
        halted_at: str | None = None
        halt_message: str | None = None

        for batch in plan.batches:
            runnable: list[str] = []
            for step_id in batch:
                planned = plan.steps[step_id]
                if halted_at is not None:
                    status[step_id] = "skipped"
                    evidence[step_id] = skipped_evidence(
                        step_id=step_id, capability=planned.step.capability, version=planned.descriptor.version
                    )
                    continue
                blocked = [d for d in planned.step.depends_on if status.get(d) in ("failed", "skipped")]
                if blocked:
                    status[step_id] = "skipped"
                    evidence[step_id] = skipped_evidence(
                        step_id=step_id, capability=planned.step.capability, version=planned.descriptor.version
                    )
                    continue
                runnable.append(step_id)

            if not runnable:
                continue

            outcomes = await asyncio.gather(
                *(self._run_step(plan.steps[sid], ctx, definition, raw_outputs) for sid in runnable)
            )

            for step_id, (ev, result, halt) in zip(runnable, outcomes):
                evidence[step_id] = ev
                if result is not None:
                    results[step_id] = result
                    raw_outputs[step_id] = result.output
                status[step_id] = "done" if ev.success else "failed"
                if halt is not None and halted_at is None:
                    halted_at = step_id
                    halt_message = halt

        composer = ResultComposer(definition)
        return composer.compose(results=results, evidence=evidence, halted_at=halted_at, halt_message=halt_message)

    async def _run_step(
        self,
        planned: PlannedStep,
        ctx: WorkflowExecutionContext,
        definition: WorkflowDefinition,
        raw_outputs: dict[str, dict[str, Any] | None],
    ) -> tuple[StepEvidence, CapabilityResult | None, str | None]:
        if planned.step.for_each is not None:
            return await self._run_for_each_step(planned, ctx, definition, raw_outputs)

        step = planned.step
        descriptor = planned.descriptor

        payload = _substitute(step.input, variables=ctx.variables, raw_outputs=raw_outputs)
        connection_id_override = _resolve_step_connection_id(
            step.connection_id, variables=ctx.variables, raw_outputs=raw_outputs
        )
        step_ctx = ctx.step_context(
            workflow_name=definition.name,
            workflow_version=definition.version,
            step_id=step.id,
            connection_id_override=connection_id_override,
        )

        max_attempts = 1
        backoff = 0.0
        if step.retry is not None and not descriptor.permissions.mutating:
            max_attempts = step.retry.max_attempts
            backoff = step.retry.backoff_seconds

        last_error: str | None = None
        async with self._guard():
            for attempt in range(1, max_attempts + 1):
                try:
                    call = self._invoker.invoke(
                        descriptor.name, CapabilityRequest(payload=payload), step_ctx, version=descriptor.version
                    )
                    if step.timeout_seconds is not None:
                        result = await asyncio.wait_for(call, timeout=step.timeout_seconds)
                    else:
                        result = await call
                except ApprovalRequired as exc:
                    ev = build_evidence(
                        step_id=step.id,
                        capability=descriptor.name,
                        version=descriptor.version,
                        input_payload=payload,
                        success=False,
                        output=None,
                        execution_ms=None,
                        correlation_id=step_ctx.correlation_id,
                        approval_required=True,
                        error=exc.message,
                    )
                    return ev, None, (
                        f"Step {step.id!r} ({descriptor.qualified_name}) requires human approval "
                        f"and cannot proceed here: {exc.message}"
                    )
                except (CapabilityError, TimeoutError) as exc:
                    last_error = str(exc)
                    if attempt < max_attempts:
                        if backoff:
                            await asyncio.sleep(backoff)
                        continue
                    ev = build_evidence(
                        step_id=step.id,
                        capability=descriptor.name,
                        version=descriptor.version,
                        input_payload=payload,
                        success=False,
                        output=None,
                        execution_ms=None,
                        correlation_id=step_ctx.correlation_id,
                        error=last_error,
                    )
                    halt = None if step.continue_on_error else f"Step {step.id!r} failed: {last_error}"
                    return ev, None, halt

                ev = build_evidence(
                    step_id=step.id,
                    capability=descriptor.name,
                    version=descriptor.version,
                    input_payload=payload,
                    success=result.success,
                    output=result.output,
                    execution_ms=result.execution_ms,
                    correlation_id=result.correlation_id,
                    error=result.error.message if result.error else None,
                )
                if result.success:
                    return ev, result, None
                if attempt < max_attempts:
                    if backoff:
                        await asyncio.sleep(backoff)
                    continue
                halt = None if step.continue_on_error else f"Step {step.id!r} failed: {ev.error}"
                return ev, result, halt

        raise AssertionError("unreachable: the retry loop always returns")  # pragma: no cover

    async def _run_for_each_step(
        self,
        planned: PlannedStep,
        ctx: WorkflowExecutionContext,
        definition: WorkflowDefinition,
        raw_outputs: dict[str, dict[str, Any] | None],
    ) -> tuple[StepEvidence, CapabilityResult | None, str | None]:
        """Generalizes `revenue_integrity.portfolio_report`'s own hand-rolled `asyncio.gather` fan-out
        loop into the engine: runs `step.capability` once per item in `step.for_each`'s resolved
        list, bounded by `MAX_FOR_EACH_ITEMS`/`MAX_FOR_EACH_CONCURRENCY` — the same numbers that
        capability already proved out. A per-item failure becomes a failed ROW, never a failed
        STEP ("a claim that fails to assess becomes a failed row, not a failed report" — that
        capability's own docstring, generalized). `step.retry` is NOT applied per item this round
        (the hand-rolled precedent has no retry either); `step.timeout_seconds`, if set, still
        bounds each individual item's invocation.

        `CapabilityResult.output` is contractually `dict[str, Any] | None` (shared/fabric/contracts) —
        it can never be a bare list, so the aggregate rows are wrapped as `output["items"]`, not
        `output` itself. A downstream step reads the whole list via `"$steps.<id>.items"` (a normal
        dotted-path reference to a dict field), not a bare `"$steps.<id>"`.
        """
        step = planned.step
        descriptor = planned.descriptor
        connection_id_override = _resolve_step_connection_id(
            step.connection_id, variables=ctx.variables, raw_outputs=raw_outputs
        )
        step_ctx = ctx.step_context(
            workflow_name=definition.name,
            workflow_version=definition.version,
            step_id=step.id,
            connection_id_override=connection_id_override,
        )

        items = _resolve_placeholder(step.for_each, variables=ctx.variables, raw_outputs=raw_outputs)

        def _failed(message: str) -> tuple[StepEvidence, CapabilityResult | None, str | None]:
            ev = StepEvidence(
                step_id=step.id, capability=descriptor.name, version=descriptor.version, success=False,
                input_hash=hash_value({"for_each": step.for_each}),
                error=message,
            )
            halt = None if step.continue_on_error else f"Step {step.id!r} failed: {message}"
            return ev, None, halt

        if not isinstance(items, list):
            # Say WHY, not just what type came back. A bare "got NoneType" is indistinguishable
            # between a misspelled field, a null field, and a step that produced nothing — and the
            # replan that follows can only correct the mistake if the message names it.
            reason = ""
            if step.for_each.startswith(STEP_PREFIX):
                source_id, _, rest = step.for_each[len(STEP_PREFIX):].partition(".")
                if rest:
                    detail = describe_step_path(raw_outputs.get(source_id), rest)
                    if detail:
                        reason = f" — step {source_id!r}: {detail}"
            return _failed(
                f"for_each source {step.for_each!r} did not resolve to a list "
                f"(got {type(items).__name__}){reason}."
            )
        if len(items) > MAX_FOR_EACH_ITEMS:
            return _failed(
                f"for_each source {step.for_each!r} resolved to {len(items)} items, exceeding the max of "
                f"{MAX_FOR_EACH_ITEMS}."
            )

        started = time.monotonic()
        semaphore = asyncio.Semaphore(MAX_FOR_EACH_CONCURRENCY)

        async def run_one(item: Any) -> dict[str, Any]:
            payload = _substitute(step.input, variables=ctx.variables, raw_outputs=raw_outputs, item=item)
            async with semaphore:
                try:
                    call = self._invoker.invoke(
                        descriptor.name, CapabilityRequest(payload=payload), step_ctx, version=descriptor.version
                    )
                    result = (
                        await asyncio.wait_for(call, timeout=step.timeout_seconds)
                        if step.timeout_seconds is not None
                        else await call
                    )
                except ApprovalRequired as exc:
                    return {"item": item, "output": None, "error": exc.message, "approval_required": True}
                except (CapabilityError, TimeoutError) as exc:
                    return {"item": item, "output": None, "error": str(exc), "approval_required": False}
            if not result.success:
                error = result.error.message if result.error else "unknown failure"
                return {"item": item, "output": None, "error": error, "approval_required": False}
            return {"item": item, "output": result.output, "error": None, "approval_required": False}

        rows = list(await asyncio.gather(*(run_one(item) for item in items)))
        execution_ms = int((time.monotonic() - started) * 1000)
        failed_rows = [r for r in rows if r["error"] is not None]
        approval_rows = [r for r in rows if r["approval_required"]]

        output = {"items": rows, "items_evaluated": len(rows), "items_failed": len(failed_rows)}
        ev = StepEvidence(
            step_id=step.id, capability=descriptor.name, version=descriptor.version,
            # The step itself ran to completion regardless of per-item outcomes — matches
            # portfolio_report's own "a failed claim is a failed row, not a failed report", UNLESS
            # an item genuinely required human approval, which this engine (same as _run_step's
            # single-invocation path) cannot resolve on its own and must halt for.
            success=not approval_rows,
            input_hash=hash_value({"for_each": step.for_each, "items": items}),
            output_hash=hash_value(output),
            execution_ms=execution_ms,
            correlation_id=step_ctx.correlation_id,
            approval_required=bool(approval_rows),
            error=(f"{len(failed_rows)}/{len(rows)} items failed." if failed_rows else None),
        )
        if approval_rows:
            halt = (
                f"Step {step.id!r} ({descriptor.qualified_name}) requires human approval for "
                f"{len(approval_rows)} item(s) and cannot proceed here."
            )
            return ev, None, halt

        result = CapabilityResult(
            success=True, capability=descriptor.name, version=descriptor.version,
            output=output, correlation_id=step_ctx.correlation_id, execution_ms=execution_ms,
        )
        return ev, result, None
