"""
Real Postgres exercise of `recent_turns_context` (app/graph/nodes/_conversation_history.py) —
mirrors test_audit_chain.py's own convention (the actual hiva_orchestrator database, no mocking of
the DB layer), because the point of this file is proving the real "exclude the just-persisted
current turn" filtering and the real bounding/truncation, not a mocked approximation of them.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from app.core.database import async_session
from app.graph.nodes._conversation_history import _MAX_CHARS, _MAX_TURNS, recent_turns_context
from app.repositories.conversation_repo import ConversationRepository
from app.repositories.tenant_repo import TenantRepository


@pytest.fixture
async def conversation_id() -> str:
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(
            f"org-{uuid.uuid4()}"
        )
        conversation = await ConversationRepository(session).create(tenant.tenant_id, user_id="u1")
        await session.commit()
        return str(conversation.conversation_id)


async def _add(conversation_id: str, role: str, text: str) -> None:
    async with async_session() as session:
        await ConversationRepository(session).add_message(uuid.UUID(conversation_id), role=role, content={"text": text})
        await session.commit()


async def test_no_messages_returns_none(conversation_id):
    result = await recent_turns_context(conversation_id, current_user_text="hello")
    assert result is None


async def test_excludes_the_current_turns_own_just_persisted_message(conversation_id):
    await _add(conversation_id, "user", "Can you pull up claim CLM0657298413?")
    await _add(conversation_id, "assistant", "Claim CLM0657298413 is not ready to submit.")
    await _add(conversation_id, "user", "give me the report on that claim")  # the "current" turn

    result = await recent_turns_context(conversation_id, current_user_text="give me the report on that claim")

    assert result == [
        {"role": "user", "text": "Can you pull up claim CLM0657298413?"},
        {"role": "assistant", "text": "Claim CLM0657298413 is not ready to submit."},
    ]


async def test_only_excludes_the_trailing_message_when_it_matches_exactly(conversation_id):
    """A prior message that happens to share the SAME text as an earlier, different turn must not
    be excluded — only the actual trailing entry is ever dropped."""
    await _add(conversation_id, "user", "same text")
    await _add(conversation_id, "assistant", "ok")
    await _add(conversation_id, "user", "same text")  # the "current" turn, identical text to turn 1

    result = await recent_turns_context(conversation_id, current_user_text="same text")

    assert result == [
        {"role": "user", "text": "same text"},
        {"role": "assistant", "text": "ok"},
    ]


async def test_bounded_to_max_turns(conversation_id):
    for i in range(_MAX_TURNS + 5):
        await _add(conversation_id, "user" if i % 2 == 0 else "assistant", f"message {i}")
    await _add(conversation_id, "user", "current message")

    result = await recent_turns_context(conversation_id, current_user_text="current message")

    assert result is not None
    assert len(result) == _MAX_TURNS
    # most recent prior turns, not the oldest ones
    assert result[-1]["text"] == f"message {_MAX_TURNS + 4}"


async def test_truncates_long_messages(conversation_id):
    long_text = "x" * (_MAX_CHARS + 100)
    await _add(conversation_id, "user", long_text)
    await _add(conversation_id, "user", "current")

    result = await recent_turns_context(conversation_id, current_user_text="current")

    assert result is not None
    assert len(result[0]["text"]) == _MAX_CHARS


async def test_unknown_conversation_id_degrades_to_none():
    result = await recent_turns_context(str(uuid.uuid4()), current_user_text="hello")
    assert result is None


async def test_malformed_conversation_id_degrades_to_none_not_a_crash():
    result = await recent_turns_context("not-a-uuid", current_user_text="hello")
    assert result is None
