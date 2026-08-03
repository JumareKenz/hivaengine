"""
Typed failures for the Composition Engine — mirrors `shared/fabric/contracts/errors.py`'s shape
(stable `code`/`status_code`) so a workflow failure is exactly as translatable to HTTP as a
capability failure is, via the same one-mapping-per-status-code pattern the capability API uses.

A halted run (a step required approval, or a step failed under fail-fast policy) is deliberately
NOT modeled as an exception here — it is a completed `WorkflowResult` with `success=False` and
`halted_at` set, the same way `CapabilityResult` itself models "ran but didn't fully succeed"
rather than raising. These exceptions are for requests that never got to run at all: an unknown
workflow, a structurally invalid graph, or a plan that failed validation before execution began.
"""

from typing import Any

from pydantic import BaseModel, Field


class WorkflowErrorInfo(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class WorkflowError(Exception):
    """Base for every failure the Composition Engine recognises. Subclasses set `code`/
    `status_code` as class attributes, same reasoning as `CapabilityError`: a failure mode is
    part of the contract, not something a call site invents on the fly."""

    code: str = "workflow_error"
    status_code: int = 500

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_info(self) -> WorkflowErrorInfo:
        return WorkflowErrorInfo(code=self.code, message=self.message, details=self.details)


class WorkflowNotFound(WorkflowError):
    code = "workflow_not_found"
    status_code = 404


class WorkflowVersionNotFound(WorkflowError):
    code = "workflow_version_not_found"
    status_code = 404


class WorkflowAlreadyRegistered(WorkflowError):
    code = "workflow_already_registered"
    status_code = 409


class InvalidWorkflowGraph(WorkflowError):
    """A structural problem in `depends_on` or a `$steps.` reference: a dangling reference, an
    undeclared data dependency, or a cycle. Raised by `WorkflowGraph`, mirroring
    `CapabilityRegistry.validate_dependencies()`'s `InvalidCapabilityGraph`."""

    code = "invalid_workflow_graph"
    status_code = 400


class WorkflowValidationFailed(WorkflowError):
    """A step names a capability that does not exist, that the caller isn't authorized for, or
    that is administratively disabled — or the workflow's declared `read_only`/
    `required_permissions` don't match what its steps actually require. Raised by
    `Planner.plan()`. This is where the brief's "if a capability does not exist, the workflow
    must fail validation rather than inventing one" requirement is enforced, as a real registry
    lookup rather than a guess."""

    code = "workflow_validation_failed"
    status_code = 422
