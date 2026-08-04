"""
Who is asking, on whose behalf, as part of which traced operation.

This is the tenant-aware context every capability execution is scoped by. It is constructed by the
*host* from a verified credential (see the orchestrator's app/core/auth.py — RS256 JWT, no
header-trust bypass) and passed down; a capability never derives its own tenancy, which is what
makes "capability X leaked tenant A's data to tenant B" a host-level bug that can be fixed in one
place rather than a bug class that recurs in every capability.

Deliberately a superset of, and cleanly mappable onto, the orchestrator's existing
`ConnectorContext` (app/tools/connectors/base.py) — the ConnectorCapability adapter translates one
to the other with no information invented and none lost.
"""

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


def _new_correlation_id() -> str:
    return str(uuid.uuid4())


class CapabilityContext(BaseModel):
    """Immutable per-invocation context. Frozen because a capability handing a mutated context to a
    downstream call is exactly how tenant scoping silently widens."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    user_id: str | None = None
    roles: list[str] = Field(default_factory=list)
    actor_type: str = "user"  # "user" | "service" | "system" — matches AuditRepository.record()

    correlation_id: str = Field(default_factory=_new_correlation_id)
    """Ties every audit row, log line, span, and emitted event from one invocation together.
    Generated here if the caller didn't supply one, so it can never be absent."""

    connection_id: str | None = None
    """Which of the tenant's registered connections to act against. None => the tenant default,
    resolved by whatever the capability delegates to."""

    bearer_token: str | None = None
    """Forwarded verbatim for upstreams that authorize per-user rather than per-service (admin_chat's
    DHIS2 routes are `require_org_member`-gated, for instance). Never logged — see
    shared/fabric/observability's redaction list."""

    attributes: dict[str, Any] = Field(default_factory=dict)
    """Host-specific extras (conversation_id, turn_id, ...). Opaque to the platform core: it is
    carried and logged, never interpreted, so a host can enrich context without a core change."""

    def with_correlation_id(self, correlation_id: str) -> "CapabilityContext":
        """The one sanctioned way to derive a modified context — used when a host adopts an
        inbound correlation id (e.g. from a traceparent header) after construction."""
        return self.model_copy(update={"correlation_id": correlation_id})

    def with_connection_id(self, connection_id: str) -> "CapabilityContext":
        """Sibling to `with_correlation_id` (Layer 4: LLM Ad Hoc Connection Disambiguation) — used
        when a single-capability ad hoc selection carries its own `connection_id` (an LLM-chosen,
        deterministically re-validated override, never trusted outright), distinct from the
        whole-turn default already on `self.connection_id`."""
        return self.model_copy(update={"connection_id": connection_id})
