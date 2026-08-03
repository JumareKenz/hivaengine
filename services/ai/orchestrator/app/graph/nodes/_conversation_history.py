"""
`plan_node`'s third optional-context call, alongside `recall_memories` (app/memory/recall.py) and
`recent_artifact_context` (app/artifacts/context.py) — gives `select_capability_or_workflow` real
prior turns from THIS SAME, ongoing conversation. Closes a real gap found live during an end-to-end
"as a user" session: a follow-up like "give me the report on *that claim*" or "remind me what *the
first claim we looked at*'s status was" had no way to resolve, because `conversations.py`'s
`initial_state` never loaded any prior message into `GraphState` at all — the selection LLM call
saw only the current turn's bare text. Confirmed by reading `send_message`'s full initial_state
construction, not assumed.

Distinct from `recall_memories`: that searches PAST conversations via the Memory Layer's
best-effort Postgres FTS, keyed on the "analysis" kind, and is already documented as inconsistently
used by the model. This is the current conversation's own literal transcript — a much simpler,
much more directly relevant signal for resolving "that claim"/"the first one"-style references.

Bounded (`_MAX_TURNS`) and truncated per-message (`_MAX_CHARS`) for the same reason
`recent_artifact_context` caps projected rows — an unbounded chat transcript would blow out the
selection prompt's token budget on a long-running conversation.
"""

import logging
import uuid

from app.core.database import async_session
from app.repositories.conversation_repo import ConversationRepository

logger = logging.getLogger("hiva.graph.conversation_history")

_MAX_TURNS = 24
"""Last 24 messages (~12 user/assistant exchanges). Originally 12 — widened after a real,
live 10-turn E2E session found the tighter bound scrolled the very first turn's claim id out of
the window by turn 10, exactly the "the first claim we looked at" case this feature exists to
cover. At `_MAX_CHARS` truncation each, 24 messages is still a modest addition to the selection
prompt's budget (comfortably smaller than the capability/workflow catalogue already in that same
prompt), so there's little cost to being generous here."""

_MAX_CHARS = 400
"""Per-message truncation, matching this codebase's other bounded-prompt-context caps (e.g.
`recent_artifact_context`'s `_MAX_ROWS`) — a long assistant reply shouldn't dominate the budget."""


async def recent_turns_context(
    conversation_id: str, *, current_user_text: str
) -> list[dict[str, str]] | None:
    """Returns the conversation's recent prior turns (oldest first), or `None` when there's
    nothing to show or the lookup itself failed — same defensive posture as `recall_memories`
    and `recent_artifact_context`, so a DB hiccup degrades a turn's context, never crashes it.

    The current turn's own user message is already committed by `send_message` before the graph
    runs (see conversations.py's module docstring on turn/thread lifecycle), so a naive "last N
    messages" fetch would include it as its own trailing entry — filtered out here by exact text
    match, since `current_user_text` is passed in as the one thing the caller already knows for
    certain about this turn.
    """
    try:
        async with async_session() as session:
            # `list_messages` orders ascending (oldest first) and its `limit` is a hard cap on
            # that ascending scan — passing `_MAX_TURNS + 1` there would return the OLDEST
            # `_MAX_TURNS + 1` messages of a long conversation, not the most recent ones. A real
            # bug caught by this module's own test on a >_MAX_TURNS-message conversation, not
            # hypothetical. Fetches at its existing default bound (200, same as the real
            # GET conversation history route already accepts) and slices the tail in Python
            # instead — same "bound generously, then slice for the prompt" pattern
            # `recent_artifact_context` already uses for its own row caps.
            messages = await ConversationRepository(session).list_messages(uuid.UUID(conversation_id))
    except Exception as exc:  # noqa: BLE001 — a lookup failure must degrade to "nothing found," never crash the turn
        logger.warning("Recent-turns lookup failed (%r); continuing without it.", exc)
        return None

    if messages and messages[-1].role == "user" and (messages[-1].content or {}).get("text") == current_user_text:
        messages = messages[:-1]  # this turn's own just-persisted message, not prior history

    turns: list[dict[str, str]] = []
    for m in messages[-_MAX_TURNS:]:
        text = (m.content or {}).get("text")
        if not text:
            continue
        turns.append({"role": m.role, "text": text[:_MAX_CHARS]})
    return turns or None
