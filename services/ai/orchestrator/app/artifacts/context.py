"""
`plan_node`'s one call into artifact lineage — Editable Artifacts' counterpart to
`app/memory/recall.py`: a defensive wrapper that never crashes or blocks a turn over an optional
lookup, same posture as `recall_memories`/`select_capability_or_workflow`'s LLM call. Returns a
bounded projection of the artifact a follow-up message most likely means to edit, or `None` when
there's nothing to project or the lookup itself failed — `_capability_selection.py` only adds a
system message when this is non-`None`.

Scoped to the CURRENT conversation only (`get_latest_for_conversation`), not the whole workspace —
"this report" in a follow-up message means what's already being discussed here, not a fuzzy pick
among everything a workspace has ever produced. `target_artifact_id`, when given, is the explicit
override (already tenant-ownership-validated by the caller — see
`app/api/v2/conversations.py::send_message`'s `SendMessageRequest.target_artifact_id` handling —
so this module trusts it rather than re-checking).

The projection NEVER includes `content_base64` — same "never leak binary into a prompt" discipline
`app/graph/nodes/_artifacts.py`'s own module docstring already states for its builders. Rows are
capped so a large table/chart artifact can't blow out the selection prompt's token budget.
"""

import logging
import uuid
from typing import Any

from app.core.database import async_session
from app.repositories.artifact_repo import ArtifactRepository

logger = logging.getLogger("hiva.artifacts.context")

_MAX_ROWS = 10
_MAX_CHARTS = 5
"""Living Dashboards — a many-chart dashboard's charts each carry their own `data` array; without
this, projecting all of them could blow out the selection prompt's token budget the same way an
uncapped `_MAX_ROWS` would for a single large table/chart."""


def _project(artifact) -> dict[str, Any]:
    spec = artifact.spec or {}
    projected: dict[str, Any] = {"artifact_id": str(artifact.artifact_id), "type": artifact.type}

    if artifact.type == "table":
        projected["columns"] = spec.get("columns")
        projected["rows"] = (spec.get("rows") or [])[:_MAX_ROWS]
    elif artifact.type == "chart":
        projected["encoding"] = spec.get("encoding")
        projected["data"] = (spec.get("data") or [])[:_MAX_ROWS]
    elif artifact.type == "document":
        projected["filename"] = spec.get("filename")
        projected["source_title"] = spec.get("source_title")
        projected["source_columns"] = spec.get("source_columns")
        projected["source_data"] = (spec.get("source_data") or [])[:_MAX_ROWS] or None
    elif artifact.type == "dashboard":
        # dashboard_artifact() (app/graph/nodes/_artifacts.py) stores each composed chart's real
        # spec inline — real data to reuse for "add another chart"/"compare with 2024", not
        # something that needs a separate retention mechanism the way document's source_* fields
        # do.
        charts = (spec.get("charts") or [])[:_MAX_CHARTS]
        projected["layout"] = spec.get("layout")
        projected["charts"] = [
            {
                "chartType": c.get("chartType"),
                "encoding": c.get("encoding"),
                "data": (c.get("data") or [])[:_MAX_ROWS],
            }
            for c in charts
        ]
    return projected


async def recent_artifact_context(
    conversation_id: str, *, target_artifact_id: str | None = None
) -> dict[str, Any] | None:
    try:
        async with async_session() as session:
            repo = ArtifactRepository(session)
            if target_artifact_id:
                artifact = await repo.get(uuid.UUID(target_artifact_id))
            else:
                artifact = await repo.get_latest_for_conversation(uuid.UUID(conversation_id))
    except Exception as exc:  # noqa: BLE001 — a lookup failure must degrade to "nothing found," never crash the turn
        logger.warning("Recent-artifact lookup failed (%r); continuing without it.", exc)
        return None
    if artifact is None:
        return None
    return _project(artifact)
