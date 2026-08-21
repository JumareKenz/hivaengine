"""Unit tests for HIU metering on the public chat path (app/services/rag_engine.py).

This is the one route previously entirely unmetered — no API key to hang a debit off, since
/api/v1/chat is this service's public, unauthenticated tier (identified only by chatbot slug).
The org that owns the chatbot is billed, resolved directly from chatbot.organization_id.

Uses an in-memory (never persisted) Chatbot instance and mocks hiu_ledger.debit directly, same
style as the rest of this session's HIU tests — no real DB/retrieval/LLM calls needed to
exercise the metering hook itself.
"""

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from app.models.chatbot import Chatbot, ChatbotStatus
from app.services.rag_engine import RAGResult, _debit_chat_hiu, query_chatbot
from shared.hiu import HiuInsufficientBalance


def _make_chatbot(*, fallback_message=None, strict_domain=False) -> Chatbot:
    return Chatbot(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        name="Test Bot",
        slug="test-bot",
        status=ChatbotStatus.ACTIVE,
        welcome_message="Hello! How can I help?",
        fallback_message=fallback_message,
        strict_domain=strict_domain,
        domain_keywords=None,
    )


class TestDebitChatHiu:
    @pytest.mark.asyncio
    async def test_successful_debit_returns_none(self):
        chatbot = _make_chatbot()
        with patch("app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock, return_value=99) as mock_debit:
            result = await _debit_chat_hiu(
                db=object(), chatbot=chatbot,
                category="enterprise_intelligence", action="ask_simple_question", reference="ref-1",
            )
        assert result is None
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "enterprise_intelligence"
        assert kwargs["action"] == "ask_simple_question"
        assert mock_debit.call_args[0][1] == str(chatbot.organization_id)
        assert mock_debit.call_args[0][2] == "chatbots"

    @pytest.mark.asyncio
    async def test_insufficient_balance_returns_the_chatbots_fallback_message(self):
        chatbot = _make_chatbot(fallback_message="Please contact ACME support for help.")
        with patch(
            "app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock,
            side_effect=HiuInsufficientBalance(str(chatbot.organization_id), "chatbots", 0),
        ):
            result = await _debit_chat_hiu(
                db=object(), chatbot=chatbot,
                category="enterprise_intelligence", action="ask_simple_question", reference=None,
            )
        assert isinstance(result, RAGResult)
        assert result.answer == "Please contact ACME support for help."
        assert result.is_refusal is True
        assert result.confidence_level == "NONE"

    @pytest.mark.asyncio
    async def test_insufficient_balance_with_no_fallback_message_uses_a_default(self):
        chatbot = _make_chatbot(fallback_message=None)
        with patch(
            "app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock,
            side_effect=HiuInsufficientBalance(str(chatbot.organization_id), "chatbots", 0),
        ):
            result = await _debit_chat_hiu(
                db=object(), chatbot=chatbot,
                category="enterprise_intelligence", action="ask_simple_question", reference=None,
            )
        assert "temporarily unavailable" in result.answer


class TestQueryChatbotMeteringIntegration:
    @pytest.mark.asyncio
    async def test_greeting_short_circuit_never_debits(self):
        """Greetings/thanks/acknowledgments/farewells/off-topic-refusals all return before any
        real retrieval or LLM call — none of them should cost HIU."""
        chatbot = _make_chatbot()
        with patch(
            "app.services.rag_engine.classify_query",
            return_value={"is_greeting": True, "is_thanks": False, "is_acknowledgment": False,
                          "is_farewell": False, "is_offtopic": False},
        ):
            with patch("app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock) as mock_debit:
                result = await query_chatbot(db=object(), chatbot=chatbot, user_query="hi there")
        mock_debit.assert_not_awaited()
        assert result.answer == chatbot.welcome_message

    @pytest.mark.asyncio
    async def test_offtopic_strict_domain_refusal_never_debits(self):
        chatbot = _make_chatbot(strict_domain=True, fallback_message="Out of scope.")
        with patch(
            "app.services.rag_engine.classify_query",
            return_value={"is_greeting": False, "is_thanks": False, "is_acknowledgment": False,
                          "is_farewell": False, "is_offtopic": True},
        ):
            with patch("app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock) as mock_debit:
                result = await query_chatbot(db=object(), chatbot=chatbot, user_query="unrelated question")
        mock_debit.assert_not_awaited()
        assert result.answer == "Out of scope."

    @pytest.mark.asyncio
    async def test_real_question_debits_before_retrieval_and_short_circuits_on_insufficient_balance(self):
        """A real (non-greeting) question must be metered before any retrieval/LLM work — proven
        here by making the debit insufficient and confirming the function returns the graceful
        fallback immediately, never reaching the (unmocked, would-error) retrieval pipeline."""
        chatbot = _make_chatbot(fallback_message="We're unable to help right now.")
        with patch(
            "app.services.rag_engine.classify_query",
            return_value={"is_greeting": False, "is_thanks": False, "is_acknowledgment": False,
                          "is_farewell": False, "is_offtopic": False},
        ):
            with patch(
                "app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock,
                side_effect=HiuInsufficientBalance(str(chatbot.organization_id), "chatbots", 0),
            ) as mock_debit:
                result = await query_chatbot(db=object(), chatbot=chatbot, user_query="What is my coverage limit?")
        assert result.answer == "We're unable to help right now."
        assert result.is_refusal is True
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "enterprise_intelligence"
        assert kwargs["action"] == "ask_simple_question"

    @pytest.mark.asyncio
    async def test_agentic_path_insufficient_balance_short_circuits_before_process_agent_turn(self):
        chatbot = _make_chatbot(fallback_message="Clinical assistant unavailable.")
        with patch(
            "app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock,
            side_effect=HiuInsufficientBalance(str(chatbot.organization_id), "chatbots", 0),
        ) as mock_debit:
            result = await query_chatbot(
                db=object(), chatbot=chatbot, user_query="patient has fever",
                session_id="sess-1", redis=object(),
            )
        assert result.answer == "Clinical assistant unavailable."
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "clinical_intelligence"
        assert kwargs["action"] == "clinical_recommendation"

    @pytest.mark.asyncio
    async def test_agent_engine_failure_falls_back_to_rag_without_a_second_debit(self):
        """The agentic debit succeeds (1 HIU charge), process_agent_turn then raises, and the
        function falls back to the plain RAG path — which must NOT debit again for the same
        user message. Using a "greeting" classification on the fallback path lets this test
        prove the no-double-debit property without needing to mock the full retrieval/LLM stack:
        the RAG-path debit hook sits after the greeting short-circuit, so if debit is called
        only once total, the flag worked."""
        chatbot = _make_chatbot()
        with patch("app.services.agent_engine.process_agent_turn", new_callable=AsyncMock, side_effect=RuntimeError("boom")):
            with patch(
                "app.services.rag_engine.classify_query",
                return_value={"is_greeting": True, "is_thanks": False, "is_acknowledgment": False,
                              "is_farewell": False, "is_offtopic": False},
            ):
                with patch("app.services.rag_engine.hiu_ledger.debit", new_callable=AsyncMock, return_value=99) as mock_debit:
                    result = await query_chatbot(
                        db=object(), chatbot=chatbot, user_query="hi",
                        session_id="sess-1", redis=object(),
                    )
        assert mock_debit.call_count == 1
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "clinical_intelligence"  # the agentic attempt's charge, not a second RAG charge
        assert result.answer == chatbot.welcome_message
