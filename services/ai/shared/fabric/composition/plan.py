"""
Planner — validates a workflow against the live capability catalogue and produces an
`ExecutionPlan`, the only thing the Execution Engine ever runs.

Every check here is a real lookup through the injected `CapabilityIntrospector` (in the
orchestrator, satisfied structurally by `CapabilityHost` — no new adapter code, see
`shared/fabric/ports/introspection.py`), never a guess: a step naming a capability that does not
exist, that the caller isn't authorized for, or that is administratively disabled fails
validation here rather than being invented or silently skipped — the brief's "If a capability
does not exist, the workflow must fail validation" requirement, made real.

Deliberately does NOT re-check `required_roles` itself: `CapabilityIntrospector.describe()` (in
the orchestrator, `CapabilityHost.describe`) already raises `PermissionDenied` for an
unauthorized caller, exactly like resolving an unknown capability raises `CapabilityNotFound` —
one lookup, one place authorization is decided, not duplicated here.
"""

from pydantic import BaseModel, ConfigDict

from shared.fabric.composition.errors import WorkflowValidationFailed
from shared.fabric.composition.graph import WorkflowGraph
from shared.fabric.composition.workflow import WorkflowDefinition, WorkflowStep
from shared.fabric.contracts import CapabilityContext, CapabilityDescriptor, CapabilityError
from shared.fabric.ports.introspection import CapabilityIntrospector


class PlannedStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    step: WorkflowStep
    descriptor: CapabilityDescriptor


class ExecutionPlan(BaseModel):
    """Everything the Execution Engine needs and nothing it has to re-derive: the resolved
    descriptor for every step (so the engine knows the real version to invoke, and whether it may
    retry a step), and the batch order the graph computed."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    definition: WorkflowDefinition
    graph: WorkflowGraph
    steps: dict[str, PlannedStep]
    batches: list[list[str]]


class Planner:
    def __init__(self, introspector: CapabilityIntrospector) -> None:
        self._introspector = introspector

    async def plan(self, definition: WorkflowDefinition, ctx: CapabilityContext) -> ExecutionPlan:
        graph = WorkflowGraph(definition)  # raises InvalidWorkflowGraph on structural problems

        planned_steps: dict[str, PlannedStep] = {}
        required_roles: set[str] = set()

        for step in definition.steps:
            try:
                descriptor = self._introspector.describe(step.capability, step.version, ctx)
            except CapabilityError as exc:
                raise WorkflowValidationFailed(
                    f"Step {step.id!r} references "
                    f"{step.capability}{f'@{step.version}' if step.version else ''}, which "
                    f"could not be resolved: {exc.message}",
                    workflow=definition.name,
                    step=step.id,
                    capability=step.capability,
                ) from exc

            if not await self._introspector.is_enabled(descriptor.name, descriptor.version):
                raise WorkflowValidationFailed(
                    f"Step {step.id!r} references {descriptor.qualified_name}, which is "
                    "administratively disabled.",
                    workflow=definition.name,
                    step=step.id,
                    capability=descriptor.name,
                )

            if definition.read_only and descriptor.permissions.mutating:
                raise WorkflowValidationFailed(
                    f"Workflow {definition.name!r} is declared read_only, but step {step.id!r} "
                    f"({descriptor.qualified_name}) mutates state.",
                    workflow=definition.name,
                    step=step.id,
                    capability=descriptor.name,
                )

            required_roles |= set(descriptor.permissions.required_roles)
            planned_steps[step.id] = PlannedStep(step=step, descriptor=descriptor)

        declared = sorted(definition.required_permissions)
        actual = sorted(required_roles)
        if declared != actual:
            raise WorkflowValidationFailed(
                f"Workflow {definition.name!r} declares required_permissions={declared}, but "
                f"its steps actually require {actual}.",
                workflow=definition.name,
                declared=declared,
                actual=actual,
            )

        return ExecutionPlan(
            definition=definition, graph=graph, steps=planned_steps, batches=graph.batches()
        )
