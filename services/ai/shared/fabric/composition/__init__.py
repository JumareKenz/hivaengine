"""Public surface of the Composition Engine. Import from here, not from the submodules — the
split between workflow.py/graph.py/context.py/plan.py/evidence.py/engine.py/composer.py/
registry.py/errors.py is an internal organisation detail, mirroring
`shared/fabric/contracts/__init__.py`'s own convention."""

from shared.fabric.composition.composer import ResultComposer, WorkflowResult
from shared.fabric.composition.context import WorkflowExecutionContext
from shared.fabric.composition.engine import ExecutionEngine
from shared.fabric.composition.errors import (
    InvalidWorkflowGraph,
    WorkflowAlreadyRegistered,
    WorkflowError,
    WorkflowErrorInfo,
    WorkflowNotFound,
    WorkflowValidationFailed,
    WorkflowVersionNotFound,
)
from shared.fabric.composition.evidence import StepEvidence, build_evidence, hash_value, skipped_evidence
from shared.fabric.composition.graph import WorkflowGraph
from shared.fabric.composition.plan import ExecutionPlan, PlannedStep, Planner
from shared.fabric.composition.registry import WorkflowRegistry
from shared.fabric.composition.workflow import RetryPolicy, WorkflowDefinition, WorkflowStep

__all__ = [
    "ExecutionEngine",
    "ExecutionPlan",
    "InvalidWorkflowGraph",
    "PlannedStep",
    "Planner",
    "ResultComposer",
    "RetryPolicy",
    "StepEvidence",
    "WorkflowAlreadyRegistered",
    "WorkflowDefinition",
    "WorkflowError",
    "WorkflowErrorInfo",
    "WorkflowExecutionContext",
    "WorkflowGraph",
    "WorkflowNotFound",
    "WorkflowRegistry",
    "WorkflowResult",
    "WorkflowStep",
    "WorkflowValidationFailed",
    "WorkflowVersionNotFound",
    "build_evidence",
    "hash_value",
    "skipped_evidence",
]
