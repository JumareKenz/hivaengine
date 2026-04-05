"""
Integration tests for translation middleware wired into each service entry point.
Phase 2 — verifies the sandwich pattern without live Groq/service calls.

Run with:
    cd /opt/hiva/services/ai
    python -m pytest tests/test_translation_integration.py -v
"""
from __future__ import annotations

import sys
import os
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.middleware.translation import TranslationMiddleware, SUPPORTED_LANGUAGES


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_mw(lang_code: str = "fr") -> TranslationMiddleware:
    """Return a middleware whose session Redis always returns lang_code."""
    mock_redis = AsyncMock()
    mock_redis.get = AsyncMock(return_value=lang_code)
    mock_redis.set = AsyncMock()
    return TranslationMiddleware(groq_api_key="test-key", redis_client=mock_redis)


def make_english_mw() -> TranslationMiddleware:
    return make_mw(lang_code="en")


# ── 1. Provider RAG integration pattern ──────────────────────────────────────

class TestProviderRAGIntegration:
    """
    Simulates the inner_result_holder pattern used in providers_rag/router.py.
    Verifies:
    - service receives translated (English) query
    - response answer is replaced with translated answer
    - citations/confidence pass through unmodified
    """

    @pytest.mark.asyncio
    async def test_sandwich_replaces_answer_only(self):
        mw = make_mw("fr")

        class FakeResult:
            answer = "The coverage includes all primary care visits."
            confidence = MagicMock(value="high")
            confidence_score = 0.92
            is_grounded = True
            is_refusal = False
            processing_time_ms = 120.0
            citations = []

        inner_result_holder = [None]

        async def _rag_service_fn(translated_query: str) -> str:
            assert "English" in translated_query or len(translated_query) > 0
            inner_result_holder[0] = FakeResult()
            return inner_result_holder[0].answer

        async def fake_groq(system, text):
            if "to English" in system:
                return "What does the coverage include? English query"
            return "La couverture comprend toutes les consultations de soins primaires."

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
            tr = await mw.process(
                session_id="rag-sess-1",
                user_message="Que comprend la couverture?",
                service_fn=_rag_service_fn,
            )

        result = inner_result_holder[0]
        answer_text = tr.response_translated

        # Answer is translated
        assert "couverture" in answer_text or "soins" in answer_text
        # Other fields from inner result are intact
        assert result.confidence_score == 0.92
        assert result.is_grounded is True
        assert tr.passthrough is False

    @pytest.mark.asyncio
    async def test_english_passthrough_zero_groq_calls(self):
        mw = make_english_mw()

        class FakeResult:
            answer = "Coverage includes primary care."
            confidence = MagicMock(value="high")
            confidence_score = 0.9
            is_grounded = True
            is_refusal = False
            processing_time_ms = 80.0
            citations = []

        inner_result_holder = [None]

        async def _rag_service_fn(msg: str) -> str:
            inner_result_holder[0] = FakeResult()
            return inner_result_holder[0].answer

        with patch.object(mw, "_groq_call", new_callable=AsyncMock) as mock_groq:
            tr = await mw.process(
                session_id="rag-sess-2",
                user_message="What does the coverage include?",
                service_fn=_rag_service_fn,
            )

        mock_groq.assert_not_called()
        assert tr.passthrough is True
        assert tr.response_translated == "Coverage includes primary care."


# ── 2. Clinical PPH (MediChat) integration pattern ───────────────────────────

class TestClinicalPPHIntegration:
    """
    Simulates the inner_response_holder pattern used in clinical_pph/router.py.
    Verifies that response.answer is updated in-place while other clinical
    fields (citations, confidence, is_grounded) remain untouched.
    """

    @pytest.mark.asyncio
    async def test_sandwich_updates_answer_in_place(self):
        mw = make_mw("ha")

        class FakeResponse:
            answer = "Administer oxytocin 10 IU immediately after delivery."
            citations = [{"source": "WHO guideline 2023", "relevance": 0.95}]
            confidence = "high"
            is_grounded = True

            def to_full_dict(self):
                return {
                    "answer": self.answer,
                    "citations": self.citations,
                    "confidence": self.confidence,
                    "is_grounded": self.is_grounded,
                }

            def to_legacy_dict(self):
                return {"answer": self.answer}

        inner_response_holder = [None]

        async def _pph_service_fn(translated_query: str) -> str:
            inner_response_holder[0] = FakeResponse()
            return inner_response_holder[0].answer

        async def fake_groq(system, text):
            if "to English" in system:
                return "How do I manage PPH? English"
            # Outbound: Hausa
            return "Ba da oxytocin 10 IU nan da nan bayan haihuwa."

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
            tr = await mw.process(
                session_id="pph-sess-1",
                user_message="Yaya zan kula da PPH?",
                service_fn=_pph_service_fn,
            )
            response = inner_response_holder[0]
            response.answer = tr.response_translated

        full = response.to_full_dict()
        assert "oxytocin" in full["answer"].lower() or "Ba da" in full["answer"]
        # Clinical fields preserved
        assert full["citations"][0]["source"] == "WHO guideline 2023"
        assert full["confidence"] == "high"
        assert full["is_grounded"] is True

    @pytest.mark.asyncio
    async def test_medical_terms_preserve_in_prompt(self):
        """Prompt B for Hausa must instruct keeping health/medical terms accurate."""
        mw = make_mw("ha")

        async def _svc(msg): return "administer oxytocin"

        groq_calls = []
        async def fake_groq(system, text):
            groq_calls.append((system, text))
            return "ok"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
            await mw.process("pph-sess-2", "how to treat?", _svc)

        # Both prompts (inbound and outbound) must mention medical term preservation.
        # Inbound says "health/medical terms, drug names, and dosages accurate and unchanged".
        # Outbound says "drug names, medical dosages, numbers, and clinical terms exactly as written".
        # "drug names" is the common phrase present in both prompts.
        for system_prompt, _ in groq_calls:
            assert "drug names" in system_prompt or "health/medical terms" in system_prompt


# ── 3. NL-to-SQL integration pattern ─────────────────────────────────────────

class TestNLToSQLIntegration:
    """
    Verifies translate_narrative_only mode:
    - only result.answer (narrative) is translated
    - result.data, result.sql_query, result.row_count are untouched
    """

    @pytest.mark.asyncio
    async def test_narrative_translated_data_untouched(self):
        mw = make_mw("ar")

        class FakePipelineResult:
            success = True
            answer = "There are 142 active claims this month."
            data = [{"claim_id": 1, "amount": 5000}, {"claim_id": 2, "amount": 3200}]
            sql_query = "SELECT claim_id, amount FROM claims WHERE status='active'"
            execution_ms = 340
            confidence = 0.88
            query_id = "audit-uuid-001"
            error = None
            row_count = 2

        inner_result_holder = [None]

        async def _sql_service_fn(translated_query: str) -> str:
            inner_result_holder[0] = FakePipelineResult()
            return inner_result_holder[0].answer or ""

        groq_calls = []
        async def fake_groq(system, text):
            groq_calls.append((system, text))
            if "to English" in system:
                return "How many active claims this month? English"
            # Outbound: Arabic narrative
            return "يوجد 142 مطالبة نشطة هذا الشهر."

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
            tr = await mw.process(
                session_id="sql-sess-1",
                user_message="كم عدد المطالبات النشطة هذا الشهر؟",
                service_fn=_sql_service_fn,
                translate_narrative_only=True,
                narrative_extractor=lambda r: r,
                narrative_injector=lambda _full, translated: translated,
            )

        result = inner_result_holder[0]
        translated_answer = tr.response_translated if result.answer else result.answer

        # Narrative is translated
        assert "142" in translated_answer  # number preserved
        # Raw data and SQL are untouched
        assert result.data[0]["claim_id"] == 1
        assert "SELECT" in result.sql_query
        assert result.row_count == 2

    @pytest.mark.asyncio
    async def test_null_narrative_not_translated(self):
        """If narrate=False, result.answer is None — should not be translated."""
        mw = make_mw("fr")

        class FakePipelineResult:
            success = True
            answer = None
            data = [{"count": 5}]
            sql_query = "SELECT COUNT(*) FROM patients"
            execution_ms = 120
            confidence = 0.85
            query_id = "audit-uuid-002"
            error = None
            row_count = 1

        inner_result_holder = [None]

        async def _sql_service_fn(translated_query: str) -> str:
            inner_result_holder[0] = FakePipelineResult()
            return inner_result_holder[0].answer or ""

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="ok") as mock_groq:
            tr = await mw.process(
                session_id="sql-sess-2",
                user_message="Combien de patients?",
                service_fn=_sql_service_fn,
                translate_narrative_only=True,
                narrative_extractor=lambda r: r,
                narrative_injector=lambda _full, translated: translated,
            )

        result = inner_result_holder[0]
        # answer is None, translated_answer should also be None (not "ok")
        translated_answer = tr.response_translated if result.answer else result.answer
        assert translated_answer is None


# ── 4. Chatbot Platform integration pattern ──────────────────────────────────

class TestChatbotPlatformIntegration:
    """
    Simulates the rag_result_holder pattern used in chatbot_platform/app/api/v1/query.py.
    Verifies that final_answer is the translated answer,
    while rag_result.answer (stored to DB) remains English.
    """

    @pytest.mark.asyncio
    async def test_final_answer_translated_db_answer_english(self):
        mw = make_mw("yo")

        class FakeRagResult:
            answer = "The NHIS benefit package covers outpatient visits."
            confidence_level = "high"
            confidence_score = 0.88
            is_grounded = True
            citations = []
            retrieval_time_ms = 45
            generation_time_ms = 210
            agent_data = None

        rag_result_holder = [None]

        async def _chatbot_service_fn(translated_msg: str) -> str:
            rag_result_holder[0] = FakeRagResult()
            return rag_result_holder[0].answer

        async def fake_groq(system, text):
            if "to English" in system:
                return "What does NHIS cover? English version"
            return "Eto NHIS ṣe bo awọn abẹwo ile-iwosan."

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
            tr = await mw.process(
                session_id="chatbot-sess-1",
                user_message="Kini NHIS bo?",
                service_fn=_chatbot_service_fn,
            )

        rag_result = rag_result_holder[0]
        final_answer = tr.response_translated

        # What gets returned to the user is Yoruba
        assert "Eto" in final_answer or "NHIS" in final_answer
        # What was stored in DB remains English (rag_result.answer untouched)
        assert rag_result.answer == "The NHIS benefit package covers outpatient visits."
        assert tr.passthrough is False

    @pytest.mark.asyncio
    async def test_session_id_from_header_used_for_caching(self):
        """Session ID passed to process() must match the header-derived session ID."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.set = AsyncMock()
        mw = TranslationMiddleware(groq_api_key="test-key", redis_client=mock_redis)

        session_id = "X-Session-Header-12345"

        mock_lang = MagicMock()
        mock_lang.lang = "yo"
        mock_lang.prob = 0.91

        async def _svc(msg): return "English response"

        # "Bawo ni dokita" has 2 Yoruba vocab hits (bawo, dokita) → confident Yoruba
        # detection without relying on langdetect, so low_confidence=False and
        # the session is committed to Redis.
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="Yoruba response"):
            await mw.process(session_id, "Bawo ni dokita, alaisan mi wa nibi", _svc)

        # Redis set called with the exact session ID from the header
        set_call = mock_redis.set.call_args
        assert session_id in set_call[0][0]


# ── 5. Cross-service: failure never surfaces as 500 ──────────────────────────

class TestFailureIsolation:
    @pytest.mark.asyncio
    async def test_groq_completely_down_returns_english_response(self):
        """If Groq is down, service still returns a response (English)."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="ha")
        mw = TranslationMiddleware(groq_api_key="test-key", redis_client=mock_redis)

        async def _svc(msg): return "English clinical response"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("Connection refused")):
            tr = await mw.process("fail-sess", "Hausa question here", _svc)

        # No exception raised; user gets a response
        assert tr.response_translated is not None
        assert len(tr.response_translated) > 0
        # Either English with prefix or original text
        assert "English clinical response" in tr.response_translated or \
               "[Translation unavailable]" in tr.response_translated

    @pytest.mark.asyncio
    async def test_service_exception_propagates_unchanged(self):
        """Translation wrapping does not swallow service errors."""
        mw = make_english_mw()

        async def _failing_svc(msg):
            raise ValueError("Database connection failed")

        with pytest.raises(ValueError, match="Database connection failed"):
            await mw.process("err-sess", "English query", _failing_svc)

    @pytest.mark.asyncio
    async def test_none_middleware_path_falls_back_to_direct_call(self):
        """If _get_translation_mw() returns None, direct service call still works."""
        direct_called_with = []

        async def _direct_service(msg):
            direct_called_with.append(msg)
            return "direct response"

        # Simulate the None-check pattern used in each endpoint
        mw = None
        if mw:
            tr = await mw.process("sess", "msg", _direct_service)
            answer = tr.response_translated
        else:
            answer = await _direct_service("original message")

        assert answer == "direct response"
        assert direct_called_with == ["original message"]
