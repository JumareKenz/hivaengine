"""
The Memory Layer's backend-agnostic interface — `remember`/`recall`/`update`/`forget`, exactly the
shape the user asked for: "Start with a memory abstraction... backends can later become Postgres/
Neo4j/Graphiti/Redis/Vector DB. Doesn't matter. Build the interface first." `app/memory/
postgres_store.py`'s `PostgresMemoryStore` is the first (and today, only) implementation.

Every method takes the *external* tenant org id — the same public contract every graph-facing type
already uses (`CapabilityContext.tenant_id`) — deliberately, to avoid reintroducing the internal-
vs-external tenant id bug already found and fixed once this session
([[capability-aware-conversational-routing]]). Implementations resolve internal identity
themselves; callers never see or pass an internal id.

`kind` is open vocabulary, not a closed enum — matches `category`/`domain`/`tags` elsewhere in this
codebase. `"analysis"` is the one kind this session actually auto-populates
(app/api/v2/conversations.py); `"preference"`/`"policy"`/`"document"`/anything else is storable
through this exact same interface starting today, just not auto-written by anything yet.
"""

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field


class MemoryRecord(BaseModel):
    memory_id: str
    tenant_id: str
    user_id: str | None = None
    workspace_id: str | None = None
    """Workspace Context (app/models/workspace.py) — `None` means tenant-wide, not scoped to any
    one workspace. `recall()`'s workspace filter is a union, not a restriction: a workspace-scoped
    recall still sees tenant-wide memories, matching `user_id`'s own existing scoping shape."""
    kind: str
    summary: str
    references: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class MemoryStore(Protocol):
    async def remember(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        kind: str,
        summary: str,
        references: dict[str, Any],
        workspace_id: str | None = None,
    ) -> MemoryRecord: ...

    async def recall(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        query: str,
        kind: str | None = None,
        limit: int = 5,
        workspace_id: str | None = None,
    ) -> list[MemoryRecord]: ...

    async def update(
        self, memory_id: str, *, summary: str | None = None, references: dict[str, Any] | None = None
    ) -> MemoryRecord: ...

    async def forget(self, memory_id: str) -> None: ...
