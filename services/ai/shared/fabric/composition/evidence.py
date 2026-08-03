"""
Evidence Collector — what the engine records about every step it ran, so the final result
"must include execution evidence" (the brief) without inventing anything not already present.

`confidence` is the one field worth being careful about: it is populated ONLY by reading a
literal `confidence_score` or `confidence` key already present in the step's own raw output —
e.g. `knowledge.answer`'s real `AnswerOutput.confidence_score`, or `data.query`'s real
`QueryOutput.confidence` — never computed or derived. Matches this codebase's existing
"descriptive only, nothing fabricated" convention for fields like
`CapabilityDescriptor.cost_estimate_usd`.
"""

import hashlib
import json
from typing import Any

from pydantic import BaseModel


def _canonical_hash(value: Any) -> str:
    """sha256 of the canonical (sorted-key) JSON encoding, so the same logical payload always
    hashes the same way regardless of dict insertion order."""
    encoded = json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def hash_value(value: Any) -> str:
    return _canonical_hash(value)


class StepEvidence(BaseModel):
    step_id: str
    capability: str
    version: str
    success: bool

    input_hash: str
    output_hash: str | None = None

    confidence: float | None = None
    execution_ms: int | None = None
    correlation_id: str | None = None
    approval_required: bool = False
    error: str | None = None
    skipped: bool = False
    """True when a step never ran because a required upstream dependency failed or the workflow
    halted before this step's batch — distinct from a step that ran and failed on its own."""


def build_evidence(
    *,
    step_id: str,
    capability: str,
    version: str,
    input_payload: dict[str, Any],
    success: bool,
    output: dict[str, Any] | None,
    execution_ms: int | None,
    correlation_id: str | None,
    approval_required: bool = False,
    error: str | None = None,
) -> StepEvidence:
    confidence = None
    if output is not None:
        raw = output.get("confidence_score", output.get("confidence"))
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            confidence = float(raw)

    return StepEvidence(
        step_id=step_id,
        capability=capability,
        version=version,
        success=success,
        input_hash=hash_value(input_payload),
        output_hash=hash_value(output) if output is not None else None,
        confidence=confidence,
        execution_ms=execution_ms,
        correlation_id=correlation_id,
        approval_required=approval_required,
        error=error,
    )


def skipped_evidence(*, step_id: str, capability: str, version: str | None) -> StepEvidence:
    return StepEvidence(
        step_id=step_id,
        capability=capability,
        version=version or "unresolved",
        success=False,
        input_hash=hash_value({}),
        skipped=True,
        error="Skipped: an upstream dependency did not complete successfully, or the workflow halted earlier.",
    )
