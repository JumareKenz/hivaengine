"""
`WorkflowExecutionContext` — the immutable, workflow-scoped counterpart to `CapabilityContext`
(shared/fabric/contracts/context.py), frozen for the same reason: a step handing a mutated
context downstream is exactly how tenant scoping silently widens.

`variables` is the caller-supplied input to the workflow run (e.g. `claim_id`) — the only thing a
`WorkflowStep.input`'s `$var.` placeholders resolve against. It is NOT step output; step outputs
flow through `$steps.` placeholders, resolved by the Execution Engine from each step's own raw
`CapabilityResult.output`, never through this context.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from shared.fabric.contracts import CapabilityContext


class WorkflowExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    tenant_id: str
    user_id: str | None = None
    roles: list[str] = Field(default_factory=list)
    actor_type: str = "user"
    connection_id: str | None = None
    bearer_token: str | None = None
    correlation_id: str

    variables: dict[str, Any] = Field(default_factory=dict)

    def step_context(
        self,
        *,
        workflow_name: str,
        workflow_version: str,
        step_id: str,
        connection_id_override: str | None = None,
    ) -> CapabilityContext:
        """Derives the per-step `CapabilityContext` every invocation actually runs under — same
        correlation id as the whole workflow run, so it reads as one tree in the audit log
        (the existing composite-capability precedent, e.g. `revenue_integrity.assess_claim`),
        plus workflow/step identity carried in `attributes`, which `CapabilityContext` already
        documents as opaque host extras — no contract change needed to add this.

        `connection_id_override`, when given, wins over `self.connection_id` — the Multi-
        Connection Querying foundation's whole point: a single workflow run previously had exactly
        ONE connection_id for every step (this method always copied `self.connection_id`
        unconditionally); a `WorkflowStep`'s own `connection_id` (resolved by the Execution Engine
        before calling this) lets two steps in the SAME run target two different connections of
        the same connector type — e.g. two `research.query` steps, each against a different
        document corpus."""
        return CapabilityContext(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            roles=self.roles,
            actor_type=self.actor_type,
            correlation_id=self.correlation_id,
            connection_id=connection_id_override if connection_id_override is not None else self.connection_id,
            bearer_token=self.bearer_token,
            attributes={
                "workflow": workflow_name,
                "workflow_version": workflow_version,
                "step_id": step_id,
            },
        )

    @classmethod
    def from_capability_context(
        cls, ctx: CapabilityContext, *, variables: dict[str, Any]
    ) -> "WorkflowExecutionContext":
        """The one sanctioned way to start a workflow run from an already-authenticated request —
        mirrors how the capability API's `to_context()` builds a `CapabilityContext` from the
        verified caller identity, so a workflow route needs no separate identity-construction
        path."""
        return cls(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            roles=ctx.roles,
            actor_type=ctx.actor_type,
            connection_id=ctx.connection_id,
            bearer_token=ctx.bearer_token,
            correlation_id=ctx.correlation_id,
            variables=variables,
        )
