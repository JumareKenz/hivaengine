"""
`plan_node`'s one call into the Memory Layer — a defensive wrapper around
`get_memory_store().recall(...)` that never crashes or blocks a turn over an optional lookup, same
posture as every other auxiliary call in this codebase (`select_capability_or_workflow`'s LLM call,
`observe_node`'s LLM call, `_summarize`'s LLM call). Formats real recalled summaries into one
prompt-ready string, or `None` when nothing relevant was found or the lookup itself failed —
`_capability_selection.py` only adds a system message when this is non-`None`.
"""

import logging

from app.memory.postgres_store import get_memory_store

logger = logging.getLogger("hiva.memory.recall")


async def recall_memories(
    *, tenant_id: str, user_id: str | None, query: str, workspace_id: str | None = None
) -> str | None:
    try:
        records = await get_memory_store().recall(
            tenant_id=tenant_id, user_id=user_id, query=query, limit=3, workspace_id=workspace_id
        )
    except Exception as exc:  # noqa: BLE001 — a recall failure must degrade to "nothing found," never crash the turn
        logger.warning("Memory recall failed (%r); continuing without it.", exc)
        return None
    if not records:
        return None
    return "\n".join(f"- ({r.kind}) {r.summary}" for r in records)
