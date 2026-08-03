"""
Structural shape of a workflow: which steps exist, what depends on what, and the order they can
safely run in.

Same DFS cycle-detection / dangling-reference-detection shape as
`CapabilityRegistry.validate_dependencies()` (shared/fabric/registry/capability_registry.py),
applied to step ids instead of capability names — plus `batches()`, the topological-levels
scheduling a capability-name graph never needed (a capability registry's dependency graph is only
ever validated, never scheduled for parallel execution).
"""

from typing import Any

from shared.fabric.composition.errors import InvalidWorkflowGraph
from shared.fabric.composition.workflow import ITEM_PREFIX, STEP_PREFIX, WorkflowDefinition, WorkflowStep


def _uses_item_placeholder(value: Any) -> bool:
    """Whether a `"$item"`/`"$item.path"` placeholder appears anywhere in `value` (recursively,
    through dicts and lists) — `$item` is only ever substituted inside a for-each step's own
    fan-out (`ExecutionEngine`); anywhere else it would silently pass through as a dead literal
    string, so a step using it without `for_each` set is a structural error, not just unusual."""
    if isinstance(value, str):
        return value.startswith(ITEM_PREFIX)
    if isinstance(value, dict):
        return any(_uses_item_placeholder(v) for v in value.values())
    if isinstance(value, list):
        return any(_uses_item_placeholder(v) for v in value)
    return False


def _referenced_step_ids(value: Any) -> set[str]:
    """Every step id a `$steps.` placeholder anywhere in `value` (recursively, through dicts and
    lists) reads from — used to prove a step's declared `depends_on` actually covers every step
    whose output it reads, so the data dependency and the scheduling dependency can never
    silently diverge."""
    if isinstance(value, str):
        if value.startswith(STEP_PREFIX):
            return {value[len(STEP_PREFIX):].split(".", 1)[0]}
        return set()
    if isinstance(value, dict):
        found: set[str] = set()
        for v in value.values():
            found |= _referenced_step_ids(v)
        return found
    if isinstance(value, list):
        found = set()
        for v in value:
            found |= _referenced_step_ids(v)
        return found
    return set()


class WorkflowGraph:
    """Validates and schedules one `WorkflowDefinition`'s steps. Raises `InvalidWorkflowGraph`
    at construction time — a broken graph must fail before any step of it ever runs, per the same
    "fail here, not at 3am on first use" principle `CapabilityRegistry.validate_dependencies()`
    already follows."""

    def __init__(self, definition: WorkflowDefinition) -> None:
        self._definition = definition
        self._steps: dict[str, WorkflowStep] = {step.id: step for step in definition.steps}
        self._validate_structure()

    def _validate_structure(self) -> None:
        step_ids = set(self._steps)

        for step in self._definition.steps:
            missing = set(step.depends_on) - step_ids
            if missing:
                raise InvalidWorkflowGraph(
                    f"Step {step.id!r} in workflow {self._definition.name!r} depends on "
                    f"{sorted(missing)!r}, which is not a step in this workflow.",
                    workflow=self._definition.name,
                    step=step.id,
                    missing_dependencies=sorted(missing),
                )

            referenced = _referenced_step_ids(step.input)
            undeclared = referenced - set(step.depends_on)
            if undeclared:
                raise InvalidWorkflowGraph(
                    f"Step {step.id!r} in workflow {self._definition.name!r} reads $steps. "
                    f"output from {sorted(undeclared)!r} without declaring it in depends_on.",
                    workflow=self._definition.name,
                    step=step.id,
                    undeclared_sources=sorted(undeclared),
                )

            if step.for_each is not None and step.for_each.startswith(STEP_PREFIX):
                source_step_id = step.for_each[len(STEP_PREFIX):].split(".", 1)[0]
                if source_step_id not in step.depends_on:
                    raise InvalidWorkflowGraph(
                        f"Step {step.id!r} in workflow {self._definition.name!r} has for_each "
                        f"reading $steps. output from {source_step_id!r} without declaring it in "
                        "depends_on.",
                        workflow=self._definition.name,
                        step=step.id,
                        undeclared_sources=[source_step_id],
                    )

            if step.for_each is None and _uses_item_placeholder(step.input):
                raise InvalidWorkflowGraph(
                    f"Step {step.id!r} in workflow {self._definition.name!r} uses $item in its "
                    "input but has no for_each set — $item is only ever substituted during a "
                    "for-each step's fan-out.",
                    workflow=self._definition.name,
                    step=step.id,
                )

        # Standard white/grey/black DFS cycle detection, reporting the actual cycle path — same
        # shape as CapabilityRegistry.validate_dependencies().
        state: dict[str, str] = {}
        path: list[str] = []

        def visit(step_id: str) -> None:
            if state.get(step_id) == "done":
                return
            if state.get(step_id) == "visiting":
                cycle = path[path.index(step_id):] + [step_id]
                raise InvalidWorkflowGraph(
                    f"Dependency cycle in workflow {self._definition.name!r}: "
                    f"{' -> '.join(cycle)}.",
                    workflow=self._definition.name,
                    cycle=cycle,
                )
            state[step_id] = "visiting"
            path.append(step_id)
            for dependency in self._steps[step_id].depends_on:
                visit(dependency)
            path.pop()
            state[step_id] = "done"

        for step_id in self._steps:
            visit(step_id)

    def batches(self) -> list[list[str]]:
        """Topological levels: `batches()[i]` contains every step whose dependencies are all
        satisfied by everything in `batches()[0:i]`. Steps within one batch have no ordering
        constraint between them and are the Execution Engine's unit of parallelism; batches
        themselves must run in order. Step ids within a batch are sorted for determinism."""
        remaining = dict(self._steps)
        completed: set[str] = set()
        result: list[list[str]] = []

        while remaining:
            ready = sorted(
                step_id
                for step_id, step in remaining.items()
                if set(step.depends_on) <= completed
            )
            if not ready:
                raise AssertionError(  # pragma: no cover - _validate_structure already proved acyclic
                    "unreachable: a validated acyclic graph always has a ready step"
                )
            result.append(ready)
            completed |= set(ready)
            for step_id in ready:
                del remaining[step_id]

        return result

    def step(self, step_id: str) -> WorkflowStep:
        return self._steps[step_id]

    @property
    def definition(self) -> WorkflowDefinition:
        return self._definition
