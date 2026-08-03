"""
The Memory Layer's first real backend — Postgres, full-text search. `recall()` uses real
`to_tsvector`/`plainto_tsquery`/`ts_rank` (built into Postgres, no new dependency) — not a
fabricated semantic/embedding search, since no embeddings pipeline exists anywhere in the
orchestrator (RAG retrieval is delegated entirely to the separate `research.query`/
`knowledge.answer` backend). `MemoryStore`'s interface (app/memory/store.py) is the seam a
vector-backed implementation would plug into later; this is an honest first implementation, not a
placeholder pretending to be more than it is.

No separate repository indirection layer: this class talks to the DB directly, the same shape
`PostgresLifecycleStore` (app/fabric/adapters.py) already uses for a comparably small surface — a
repo class here would be exactly the premature structure this project avoids elsewhere.
"""

import json
import uuid

from sqlalchemy import text

from app.core.database import async_session
from app.memory.store import MemoryRecord
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository

_SELECT_COLUMNS = "memory_id, tenant_id, user_id, workspace_id, kind, summary, refs, created_at, updated_at"


class PostgresMemoryStore:
    async def remember(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        kind: str,
        summary: str,
        references: dict,
        workspace_id: str | None = None,
    ) -> MemoryRecord:
        async with async_session() as session:
            # get_or_create: by the time a turn completes, this tenant is real — same posture
            # app/api/v2/conversations.py's own persistence path already takes.
            tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(tenant_id)
            row = (
                await session.execute(
                    text(
                        f"INSERT INTO memories (memory_id, tenant_id, user_id, workspace_id, kind, summary, refs) "
                        f"VALUES (:memory_id, :tenant_id, :user_id, CAST(:workspace_id AS uuid), :kind, :summary, :refs) "
                        f"RETURNING {_SELECT_COLUMNS}"
                    ),
                    {
                        "memory_id": str(uuid.uuid4()), "tenant_id": tenant.tenant_id, "user_id": user_id,
                        "workspace_id": workspace_id, "kind": kind, "summary": summary,
                        "refs": json.dumps(references),
                    },
                )
            ).one()
            await session.commit()
            return _to_record(row, external_tenant_id=tenant_id)

    async def recall(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        query: str,
        kind: str | None = None,
        limit: int = 5,
        workspace_id: str | None = None,
    ) -> list[MemoryRecord]:
        async with async_session() as session:
            # Read-only — a recall must never create a tenant just to search its empty memory.
            tenant = await TenantRepository(session).get_by_chatbot_platform_org_id(tenant_id)
            if tenant is None:
                return []
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_SELECT_COLUMNS} FROM memories "
                        "WHERE tenant_id = :tenant_id "
                        "AND (user_id IS NULL OR user_id = CAST(:user_id AS VARCHAR)) "
                        "AND (CAST(:kind AS VARCHAR) IS NULL OR kind = CAST(:kind AS VARCHAR)) "
                        "AND (workspace_id IS NULL OR workspace_id = CAST(:workspace_id AS uuid)) "
                        "AND to_tsvector('english', summary) @@ plainto_tsquery('english', :query) "
                        "ORDER BY ts_rank(to_tsvector('english', summary), plainto_tsquery('english', :query)) DESC, "
                        "created_at DESC "
                        "LIMIT :limit"
                    ),
                    {
                        "tenant_id": tenant.tenant_id, "user_id": user_id, "kind": kind,
                        "workspace_id": workspace_id, "query": query, "limit": limit,
                    },
                )
            ).all()
            return [_to_record(row, external_tenant_id=tenant_id) for row in rows]

    async def update(
        self, memory_id: str, *, summary: str | None = None, references: dict | None = None
    ) -> MemoryRecord:
        async with async_session() as session:
            row = (
                await session.execute(
                    text(
                        "UPDATE memories SET "
                        "summary = COALESCE(:summary, summary), "
                        "refs = COALESCE(CAST(:refs AS jsonb), refs), "
                        "updated_at = now() "
                        "WHERE memory_id = :memory_id "
                        f"RETURNING {_SELECT_COLUMNS}"
                    ),
                    {
                        "memory_id": memory_id, "summary": summary,
                        "refs": json.dumps(references) if references is not None else None,
                    },
                )
            ).one()
            await session.commit()
            tenant = await session.get(Tenant, row.tenant_id)
            external_tenant_id = tenant.chatbot_platform_org_id if tenant else str(row.tenant_id)
            return _to_record(row, external_tenant_id=external_tenant_id)

    async def forget(self, memory_id: str) -> None:
        async with async_session() as session:
            await session.execute(text("DELETE FROM memories WHERE memory_id = :id"), {"id": memory_id})
            await session.commit()


def _to_record(row, *, external_tenant_id: str) -> MemoryRecord:
    return MemoryRecord(
        memory_id=str(row.memory_id),
        tenant_id=external_tenant_id,
        user_id=row.user_id,
        workspace_id=str(row.workspace_id) if row.workspace_id else None,
        kind=row.kind,
        summary=row.summary,
        references=row.refs or {},
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


_memory_store: PostgresMemoryStore | None = None


def get_memory_store() -> PostgresMemoryStore:
    global _memory_store
    if _memory_store is None:
        _memory_store = PostgresMemoryStore()
    return _memory_store
