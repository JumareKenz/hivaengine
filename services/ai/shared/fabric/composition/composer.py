"""
Result Composer — merges every step's evidence and raw result into one `WorkflowResult`,
projecting `WorkflowDefinition.expected_outputs` into a flat `output` dict as a convenience. Never
drops a step's raw result or evidence to build that projection — "never lose provenance" (the
brief) means the full per-step detail is always present alongside the summary.
"""

from typing import Any

from pydantic import BaseModel, Field

from shared.fabric.composition.evidence import StepEvidence
from shared.fabric.composition.workflow import WorkflowDefinition
from shared.fabric.contracts import CapabilityResult


class WorkflowResult(BaseModel):
    workflow: str
    version: str
    success: bool
    correlation_id: str | None = None

    halted_at: str | None = Field(
        default=None,
        description="Step id the run stopped at — either it raised ApprovalRequired, or it "
        "failed under fail-fast policy. None means every step that was scheduled to run, ran "
        "(individual steps may still have failed under continue_on_error).",
    )
    halt_message: str | None = None

    output: dict[str, Any] = Field(
        default_factory=dict,
        description="Projection of expected_outputs step ids -> their raw output. A convenience "
        "view, not a replacement for `steps`/`evidence` below.",
    )
    steps: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Every step that ran's raw CapabilityResult, keyed by step id."
    )
    evidence: dict[str, StepEvidence] = Field(default_factory=dict)


class ResultComposer:
    def __init__(self, definition: WorkflowDefinition) -> None:
        self._definition = definition

    def compose(
        self,
        *,
        results: dict[str, CapabilityResult],
        evidence: dict[str, StepEvidence],
        halted_at: str | None,
        halt_message: str | None,
    ) -> WorkflowResult:
        correlation_id = next((r.correlation_id for r in results.values() if r.correlation_id), None)

        output = {
            step_id: results[step_id].output
            for step_id in self._definition.expected_outputs
            if step_id in results
        }

        success = halted_at is None and all(ev.success for ev in evidence.values())

        return WorkflowResult(
            workflow=self._definition.name,
            version=self._definition.version,
            success=success,
            correlation_id=correlation_id,
            halted_at=halted_at,
            halt_message=halt_message,
            output=output,
            steps={step_id: result.model_dump(mode="json") for step_id, result in results.items()},
            evidence=evidence,
        )
