"""
`data.erase_user` (ADR-013) — GDPR Art. 17 / NDPA right-to-erasure for one end-user's data held by
this host: `conversations`, `messages`, `memories`, and their LangGraph checkpointer state
(`checkpoints`/`checkpoint_blobs`/`checkpoint_writes`, keyed by per-turn `thread_id`, joined from
`messages.content->>'turn_id'`).

`audit_events` is handled separately, by tombstone rather than deletion — see
app/governance/tombstone.py's docstring for why (hash-chained, append-only at the DB-grant level).
Tombstoning happens after the main delete transaction commits, over its own owner-role connection.

Deliberately does NOT touch `phi_token_vault` (no way to find "all rows for person X" without
decrypting every row in a tenant — a disclosed limitation, not solved here, see ADR-013) or any
connected tenant's own database (out of scope: this host only ever erases data it holds itself).

`requires_approval=True`, following `data.reidentify`'s precedent (`app/fabric/phi_reidentify.py`)
— the second capability in this codebase to use the generalized approval gate, for the same reason:
a destructive, rarely-invoked action that should never happen on a hunch."""

import time
import uuid
from typing import ClassVar

from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.database import async_session
from app.fabric.adapters import resolve_internal_tenant_id
from app.governance.tombstone import tombstone_actor
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)


class EraseUserInput(BaseModel):
    user_id: str = Field(min_length=1)
    reason: str = Field(min_length=1, description="Why this erasure is being performed — recorded on the approval record.")


class EraseUserOutput(BaseModel):
    conversations_deleted: int = 0
    messages_deleted: int = 0
    memories_deleted: int = 0
    checkpoint_threads_deleted: int = 0
    audit_events_tombstoned: int = 0


class EraseUserCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.erase_user",
        version="0.1.0",
        title="Erase one end-user's data (GDPR Art. 17 / NDPA)",
        description=(
            "Deletes a specific user's conversations, messages, memories, and LangGraph "
            "checkpointer state from this host's own database, and tombstones (redacts in place, "
            "without breaking hash-chain verification) their entries in the audit trail. Requires "
            "human approval before executing — see "
            "POST /api/v2/capabilities/approvals/{approval_id}/decide. Does not touch "
            "phi_token_vault or any connected tenant's own database — see ADR-013 for disclosed "
            "scope limits."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            mutating=True,
            requires_approval=True,
            requires_phi_access=True,
        ),
        tags=["privacy", "gdpr", "ndpa", "erasure"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit"],
        documentation="docs/platform/adr/ADR-013-right-to-erasure.md",
        input_model=EraseUserInput,
        output_model=EraseUserOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = EraseUserInput.model_validate(request.payload)
        started = time.monotonic()

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        tenant_uuid = uuid.UUID(internal_tenant_id) if internal_tenant_id else None

        conversations_deleted = 0
        messages_deleted = 0
        memories_deleted = 0
        checkpoint_threads_deleted = 0
        audit_events_tombstoned = 0

        if tenant_uuid is not None:
            async with async_session() as session:
                turn_ids = (
                    await session.execute(
                        text(
                            """
                            SELECT DISTINCT m.content->>'turn_id'
                            FROM messages m
                            JOIN conversations c ON m.conversation_id = c.conversation_id
                            WHERE c.tenant_id = :tenant_id AND c.user_id = :user_id
                              AND jsonb_exists(m.content, 'turn_id')
                            """
                        ),
                        {"tenant_id": str(tenant_uuid), "user_id": parsed.user_id},
                    )
                ).scalars().all()

                messages_result = await session.execute(
                    text(
                        """
                        DELETE FROM messages
                        WHERE conversation_id IN (
                            SELECT conversation_id FROM conversations
                            WHERE tenant_id = :tenant_id AND user_id = :user_id
                        )
                        """
                    ),
                    {"tenant_id": str(tenant_uuid), "user_id": parsed.user_id},
                )
                messages_deleted = messages_result.rowcount or 0

                conversations_result = await session.execute(
                    text("DELETE FROM conversations WHERE tenant_id = :tenant_id AND user_id = :user_id"),
                    {"tenant_id": str(tenant_uuid), "user_id": parsed.user_id},
                )
                conversations_deleted = conversations_result.rowcount or 0

                memories_result = await session.execute(
                    text("DELETE FROM memories WHERE tenant_id = :tenant_id AND user_id = :user_id"),
                    {"tenant_id": str(tenant_uuid), "user_id": parsed.user_id},
                )
                memories_deleted = memories_result.rowcount or 0

                if turn_ids:
                    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                        await session.execute(
                            text(f"DELETE FROM {table} WHERE thread_id = ANY(:turn_ids)"),
                            {"turn_ids": turn_ids},
                        )
                    checkpoint_threads_deleted = len(turn_ids)

                await session.commit()

            # audit_events.tenant_id is the INTERNAL tenant UUID, not ctx.tenant_id (the external
            # org_id claim) — PostgresAuditSink.record() resolves through the exact same
            # chatbot-platform-org-id bridge that resolve_internal_tenant_id uses (app/fabric/adapters.py),
            # so this must tombstone against the same tenant_uuid conversations/messages/memories use,
            # not the raw ctx.tenant_id.
            audit_events_tombstoned = await tombstone_actor(tenant_uuid, parsed.user_id)

        output = EraseUserOutput(
            conversations_deleted=conversations_deleted,
            messages_deleted=messages_deleted,
            memories_deleted=memories_deleted,
            checkpoint_threads_deleted=checkpoint_threads_deleted,
            audit_events_tombstoned=audit_events_tombstoned,
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Writes this host's own database; no upstream.")


def build_capabilities() -> list[EraseUserCapability]:
    return [EraseUserCapability()]
