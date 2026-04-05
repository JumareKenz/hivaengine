"""
Phase 3 tests — endpoint, hardening, logging, and end-to-end Hausa sandwich.

Run with:
    cd /opt/hiva/services/ai
    python -m pytest tests/test_translation_phase3.py -v
"""
from __future__ import annotations

import sys
import os
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.middleware.translation import TranslationMiddleware, SUPPORTED_LANGUAGES


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_mw(lang_code: str) -> TranslationMiddleware:
    mock_redis = AsyncMock()
    mock_redis.get = AsyncMock(return_value=lang_code)
    mock_redis.set = AsyncMock()
    return TranslationMiddleware(groq_api_key="test-key", redis_client=mock_redis)


def make_first_session_mw() -> TranslationMiddleware:
    """Returns a middleware where Redis reports no stored language (first message)."""
    mock_redis = AsyncMock()
    mock_redis.get = AsyncMock(return_value=None)
    mock_redis.set = AsyncMock()
    return TranslationMiddleware(groq_api_key="test-key", redis_client=mock_redis)


# ── 1. /api/v1/languages/supported endpoint ───────────────────────────────────

class TestLanguagesEndpoint:
    def test_payload_has_all_eight_languages(self):
        from chatbot_platform.app.api.v1.languages import _supported_languages_payload
        payload = _supported_languages_payload()
        assert "languages" in payload
        codes = {lang["code"] for lang in payload["languages"]}
        assert codes == {"ha", "yo", "ig", "pcm", "fr", "ar", "ff", "en"}

    def test_each_entry_has_required_fields(self):
        from chatbot_platform.app.api.v1.languages import _supported_languages_payload
        for lang in _supported_languages_payload()["languages"]:
            assert "code" in lang
            assert "name" in lang
            assert "native_name" in lang
            assert lang["code"]
            assert lang["name"]
            assert lang["native_name"]

    def test_exact_values_match_spec(self):
        from chatbot_platform.app.api.v1.languages import _supported_languages_payload
        langs_by_code = {l["code"]: l for l in _supported_languages_payload()["languages"]}

        assert langs_by_code["ha"]["name"] == "Hausa"
        assert langs_by_code["ha"]["native_name"] == "Harshen Hausa"
        assert langs_by_code["yo"]["native_name"] == "Èdè Yorùbá"
        assert langs_by_code["ig"]["native_name"] == "Asụsụ Igbo"
        assert langs_by_code["pcm"]["native_name"] == "Naijá"
        assert langs_by_code["ar"]["native_name"] == "العربية"
        assert langs_by_code["en"]["name"] == "English"
        assert langs_by_code["en"]["native_name"] == "English"

    def test_payload_is_cached(self):
        """lru_cache means same object is returned every call."""
        from chatbot_platform.app.api.v1.languages import _supported_languages_payload
        r1 = _supported_languages_payload()
        r2 = _supported_languages_payload()
        assert r1 is r2

    @pytest.mark.asyncio
    async def test_endpoint_returns_200_with_languages(self):
        from httpx import AsyncClient, ASGITransport
        from fastapi import FastAPI
        from chatbot_platform.app.api.v1.languages import router

        app = FastAPI()
        app.include_router(router)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/languages/supported")

        assert resp.status_code == 200
        data = resp.json()
        assert "languages" in data
        assert len(data["languages"]) == 8

    @pytest.mark.asyncio
    async def test_endpoint_requires_no_auth(self):
        """No Authorization header → still 200."""
        from httpx import AsyncClient, ASGITransport
        from fastapi import FastAPI
        from chatbot_platform.app.api.v1.languages import router

        app = FastAPI()
        app.include_router(router)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/languages/supported")

        assert resp.status_code == 200


# ── 1b. Session language endpoints ───────────────────────────────────────────

class TestSessionLanguageEndpoints:
    """Tests for PUT/GET /api/v1/languages/session/{session_id}."""

    def _make_app(self, mock_redis=None):
        from fastapi import FastAPI
        from chatbot_platform.app.api.v1.languages import router
        import chatbot_platform.app.core.redis_client as rc
        app = FastAPI()
        app.include_router(router)
        if mock_redis is not None:
            rc._client = mock_redis
        return app

    @pytest.mark.asyncio
    async def test_set_language_valid_code(self):
        """PUT with a valid code → 200 with language details."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock
        mock_redis = AsyncMock()
        mock_redis.set = AsyncMock()

        app = self._make_app(mock_redis)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.put(
                "/languages/session/sess-123",
                json={"language_code": "ha"},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"] == "sess-123"
        assert data["language_code"] == "ha"
        assert data["name"] == "Hausa"
        assert data["native_name"] == "Harshen Hausa"
        # Stored with "locked:" prefix so auto-detection never overrides it
        mock_redis.set.assert_called_once_with("session:sess-123:language", "locked:ha", ex=3600)

    @pytest.mark.asyncio
    async def test_set_language_english_disables_translation(self):
        """language_code 'en' is valid — sets English passthrough."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock
        mock_redis = AsyncMock()
        mock_redis.set = AsyncMock()

        app = self._make_app(mock_redis)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.put(
                "/languages/session/sess-en",
                json={"language_code": "en"},
            )

        assert resp.status_code == 200
        assert resp.json()["language_code"] == "en"

    @pytest.mark.asyncio
    async def test_set_language_invalid_code_returns_400(self):
        """Unknown language code → 400."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock

        app = self._make_app(AsyncMock())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.put(
                "/languages/session/sess-bad",
                json={"language_code": "sw"},
            )

        assert resp.status_code == 400
        assert "sw" in resp.json()["detail"]["message"]

    @pytest.mark.asyncio
    async def test_set_language_case_insensitive(self):
        """language_code is lowercased before validation."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock
        mock_redis = AsyncMock()
        mock_redis.set = AsyncMock()

        app = self._make_app(mock_redis)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.put(
                "/languages/session/sess-case",
                json={"language_code": "HA"},
            )

        assert resp.status_code == 200
        assert resp.json()["language_code"] == "ha"

    @pytest.mark.asyncio
    async def test_get_language_returns_stored_value(self):
        """GET returns the language stored in Redis (plain value — backward-compat)."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="yo")

        app = self._make_app(mock_redis)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/languages/session/sess-yo")

        assert resp.status_code == 200
        data = resp.json()
        assert data["language_code"] == "yo"
        assert data["name"] == "Yoruba"

    @pytest.mark.asyncio
    async def test_get_language_strips_locked_prefix(self):
        """GET strips the 'locked:' prefix written by the PUT endpoint."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="locked:ha")

        app = self._make_app(mock_redis)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/languages/session/sess-locked-ha")

        assert resp.status_code == 200
        data = resp.json()
        assert data["language_code"] == "ha"
        assert data["name"] == "Hausa"

    @pytest.mark.asyncio
    async def test_get_language_defaults_to_english_when_unset(self):
        """GET returns English when no language has been set for the session."""
        from httpx import AsyncClient, ASGITransport
        from unittest.mock import AsyncMock
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)

        app = self._make_app(mock_redis)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/languages/session/sess-new")

        assert resp.status_code == 200
        assert resp.json()["language_code"] == "en"

    @pytest.mark.asyncio
    async def test_set_language_redis_unavailable_returns_503(self):
        """If Redis is None, PUT returns 503."""
        from httpx import AsyncClient, ASGITransport
        import chatbot_platform.app.core.redis_client as rc

        app = self._make_app(mock_redis=None)
        rc._client = None  # explicitly None

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.put(
                "/languages/session/sess-noredis",
                json={"language_code": "ig"},
            )

        assert resp.status_code == 503


# ── 2. Structured logging — metadata only, never message content ──────────────

class TestStructuredLogging:
    @pytest.mark.asyncio
    async def test_inbound_failure_logs_session_id_and_lang(self, caplog):
        mw = make_mw("fr")
        with caplog.at_level(logging.WARNING, logger="hiva.translation"):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("timeout")):
                await mw.translate_to_english("secret patient data", "fr", session_id="sess-log-1")

        assert any("sess-log-1" in r.message for r in caplog.records)
        assert any("inbound" in r.message for r in caplog.records)
        # Message content must NOT appear in any log record
        for record in caplog.records:
            assert "secret patient data" not in record.message

    @pytest.mark.asyncio
    async def test_outbound_failure_logs_session_id_lang_point(self, caplog):
        mw = make_mw("ar")
        with caplog.at_level(logging.WARNING, logger="hiva.translation"):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("rate limit")):
                await mw.translate_from_english(
                    "clinical response text", "ar",
                    session_id="sess-log-2"
                )

        log_text = " ".join(r.message for r in caplog.records)
        assert "sess-log-2" in log_text
        assert "outbound" in log_text
        assert "ar" in log_text
        # Response content must NOT appear
        assert "clinical response text" not in log_text

    @pytest.mark.asyncio
    async def test_detection_failure_logs_point_not_content(self, caplog):
        """When _multi_strategy_detect raises entirely, detect_language logs it."""
        mw = TranslationMiddleware(groq_api_key="test-key", redis_client=None)
        with caplog.at_level(logging.WARNING, logger="hiva.translation"):
            with patch.object(mw, "_multi_strategy_detect", side_effect=Exception("detector crash")):
                mw.detect_language("confidential health data for patient X")

        log_text = " ".join(r.message for r in caplog.records)
        assert "detection" in log_text
        assert "confidential health data" not in log_text

    @pytest.mark.asyncio
    async def test_no_log_on_success(self, caplog):
        mw = make_mw("fr")
        with caplog.at_level(logging.WARNING, logger="hiva.translation"):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="translated"):
                await mw.translate_to_english("Bonjour", "fr", session_id="sess-ok")

        assert len(caplog.records) == 0

    @pytest.mark.asyncio
    async def test_process_logs_failure_on_groq_down(self, caplog):
        mw = make_mw("yo")
        with caplog.at_level(logging.WARNING, logger="hiva.translation"):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("Connection refused")):
                tr = await mw.process("sess-log-3", "Bawo ni?", AsyncMock(return_value="ok"))

        # A failure was logged
        assert len(caplog.records) > 0
        # Session ID is in the log
        log_text = " ".join(r.message for r in caplog.records)
        assert "sess-log-3" in log_text
        # User message NOT in log
        assert "Bawo ni?" not in log_text


# ── 3. Error handling fallback hierarchy ─────────────────────────────────────

class TestFallbackHierarchy:
    @pytest.mark.asyncio
    async def test_detection_failure_assumes_english_proceeds_normally(self):
        """Failure 1: detection fails → assume English → no translation, service called with original."""
        mw = TranslationMiddleware(groq_api_key="test-key", redis_client=None)

        service_calls = []
        async def _svc(msg):
            service_calls.append(msg)
            return "English response"

        with patch("langdetect.detect_langs", side_effect=Exception("crash")):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock) as mock_groq:
                tr = await mw.process("sess-f1", "Some query", _svc)

        # Service called with original message (English passthrough since detection failed → en)
        assert service_calls == ["Some query"]
        mock_groq.assert_not_called()
        assert tr.passthrough is True

    @pytest.mark.asyncio
    async def test_inbound_failure_uses_original_text_service_still_called(self):
        """Failure 2: inbound translation fails → original text sent to service."""
        mw = make_mw("ig")
        service_calls = []

        async def _svc(msg):
            service_calls.append(msg)
            return "English response"

        call_count = [0]
        async def fail_inbound(system, text):
            call_count[0] += 1
            if call_count[0] == 1:
                raise Exception("inbound groq fail")
            return "Outbound Igbo"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fail_inbound):
            tr = await mw.process("sess-f2", "Gwa m ihe m ga-eme", _svc)

        # Original Igbo text passed to service
        assert service_calls[0] == "Gwa m ihe m ga-eme"
        # User still gets a response (outbound translated)
        assert tr.response_translated is not None

    @pytest.mark.asyncio
    async def test_outbound_failure_returns_english_with_prefix(self):
        """Failure 3: outbound fails → English with prefix, never a 500."""
        mw = make_mw("ha")
        call_count = [0]

        async def fail_outbound(system, text):
            call_count[0] += 1
            if call_count[0] == 1:
                return "English query translated"
            raise Exception("outbound groq fail")

        async def _svc(msg): return "Clinical English response"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fail_outbound):
            tr = await mw.process("sess-f3", "Hausa question", _svc)

        assert tr.translation_failed is True
        assert tr.response_translated.startswith("[Translation unavailable] ")
        assert "Clinical English response" in tr.response_translated

    @pytest.mark.asyncio
    async def test_full_groq_outage_returns_english_passthrough(self):
        """Failure 4: Groq completely unavailable — full passthrough."""
        mw = make_mw("ff")  # Fulfulde session

        async def _svc(msg): return "Full English response"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("Groq unreachable")):
            tr = await mw.process("sess-f4", "Fulfulde question here", _svc)

        # Never a crash — always a response
        assert tr.response_translated is not None
        assert "Full English response" in tr.response_translated
        assert tr.translation_failed is True

    @pytest.mark.asyncio
    async def test_translation_failure_never_returns_500(self):
        """Every failure mode returns a TranslationResult, never raises."""
        for lang in ["ha", "yo", "ig", "fr", "ar", "ff"]:
            mw = make_mw(lang)
            async def _svc(msg): return "ok"
            # Groq completely broken
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("broken")):
                tr = await mw.process(f"sess-{lang}", "query text", _svc)
            assert tr is not None, f"Got None for lang={lang}"
            assert tr.response_translated is not None


# ── 4. End-to-end Hausa sandwich ─────────────────────────────────────────────

class TestHausaSandwichE2E:
    """
    End-to-end test: Hausa input → English internal processing → Hausa response.

    Uses a mocked Groq that returns realistic translations to verify the
    complete flow without making live API calls.
    """

    @pytest.mark.asyncio
    async def test_hausa_in_hausa_out(self):
        """
        Input:  "Yaya ake kula da zubar jini bayan haihuwa?" (Hausa: How to manage PPH?)
        Groq inbound → "How is postpartum hemorrhage managed?" (English)
        Service → "Administer oxytocin 10 IU IM immediately after delivery." (English)
        Groq outbound → "Ba da oxytocin 10 IU IM nan da nan bayan haihuwa." (Hausa)
        """
        mw = make_mw("ha")

        hausa_input = "Yaya ake kula da zubar jini bayan haihuwa?"
        english_translation = "How is postpartum hemorrhage managed?"
        english_response = "Administer oxytocin 10 IU IM immediately after delivery."
        hausa_response = "Ba da oxytocin 10 IU IM nan da nan bayan haihuwa."

        service_received = []
        async def _mock_clinical_service(english_query: str) -> str:
            service_received.append(english_query)
            assert english_query == english_translation, (
                f"Service should receive English, got: {english_query!r}"
            )
            return english_response

        groq_call_count = [0]
        async def mock_groq(system_prompt: str, user_text: str) -> str:
            groq_call_count[0] += 1
            if "to English" in system_prompt:
                assert user_text == hausa_input
                return english_translation
            elif "Hausa" in system_prompt:
                assert user_text == english_response
                return hausa_response
            raise AssertionError(f"Unexpected Groq call: system={system_prompt!r}")

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=mock_groq):
            tr = await mw.process(
                session_id="e2e-hausa-1",
                user_message=hausa_input,
                service_fn=_mock_clinical_service,
            )

        # Exactly 2 Groq calls: inbound + outbound
        assert groq_call_count[0] == 2, f"Expected 2 Groq calls, got {groq_call_count[0]}"

        # Service received English
        assert service_received == [english_translation]

        # User receives Hausa
        assert tr.response_translated == hausa_response

        # Internal fields for logging
        assert tr.detected_language == "ha"
        assert tr.translated_message == english_translation
        assert tr.response_english == english_response
        assert tr.original_message == hausa_input
        assert tr.passthrough is False
        assert tr.translation_failed is False
        assert tr.low_confidence_detection is False

    @pytest.mark.asyncio
    async def test_hausa_session_reuse_skips_detection(self):
        """Second message in the same Hausa session: detection skipped, 2 Groq calls only."""
        mw = make_mw("ha")  # Redis already has "ha" stored

        groq_call_count = [0]
        async def mock_groq(system, text):
            groq_call_count[0] += 1
            if "to English" in system:
                return "What is the PPH rate in Zamfara?"
            return "Mene ne adadin PPH a Zamfara?"

        with patch("langdetect.detect_langs") as mock_detect:
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=mock_groq):
                tr = await mw.process(
                    session_id="e2e-hausa-2",
                    user_message="Mene ne adadin PPH a Zamfara?",
                    service_fn=AsyncMock(return_value="The PPH rate is 12% in Zamfara."),
                )

        # langdetect never called (session language already stored)
        mock_detect.assert_not_called()
        assert groq_call_count[0] == 2
        assert tr.detected_language == "ha"

    @pytest.mark.asyncio
    async def test_hausa_nl_to_sql_narrative_only(self):
        """
        Hausa NL-to-SQL: narrative translated, raw data untouched.
        Input: Hausa question about claims
        Expected: only the narrative answer is in Hausa; data array unchanged
        """
        mw = make_mw("ha")

        hausa_query = "Nawa ne adadin da'awar da aka aike wannan wata?"
        english_query = "How many claims were submitted this month?"
        english_narrative = "A total of 847 claims were submitted in March 2026."
        hausa_narrative = "Jimillar da'awar 847 aka aike a watan Maris 2026."

        raw_data = [{"month": "2026-03", "count": 847, "status": "submitted"}]

        class FakePipelineResult:
            success = True
            answer = english_narrative
            data = raw_data
            sql_query = "SELECT MONTH(created_at), COUNT(*) FROM claims WHERE MONTH(created_at)=3"
            execution_ms = 280
            confidence = 0.91
            query_id = "audit-hausa-001"
            error = None
            row_count = 1

        inner_result_holder = [None]
        service_received = []

        async def _sql_svc(english_msg: str) -> str:
            service_received.append(english_msg)
            inner_result_holder[0] = FakePipelineResult()
            return inner_result_holder[0].answer or ""

        groq_call_count = [0]
        async def mock_groq(system, text):
            groq_call_count[0] += 1
            if "to English" in system:
                return english_query
            elif "Hausa" in system:
                return hausa_narrative
            raise AssertionError(f"Unexpected call: {system!r}")

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=mock_groq):
            tr = await mw.process(
                session_id="e2e-hausa-sql",
                user_message=hausa_query,
                service_fn=_sql_svc,
                translate_narrative_only=True,
                narrative_extractor=lambda r: r,
                narrative_injector=lambda _full, translated: translated,
            )

        result = inner_result_holder[0]
        translated_answer = tr.response_translated if result.answer else result.answer

        # Service got English
        assert service_received == [english_query]
        # Narrative is Hausa
        assert translated_answer == hausa_narrative
        # Raw data completely untouched
        assert result.data == raw_data
        assert result.data[0]["count"] == 847
        # SQL untouched
        assert "SELECT" in result.sql_query
        assert groq_call_count[0] == 2

    @pytest.mark.asyncio
    async def test_hausa_prompt_b_names_hausa(self):
        """Prompt B for Hausa must explicitly say 'Hausa' so the model knows the target."""
        mw = make_mw("ha")
        outbound_system_prompts = []

        async def capture_groq(system, text):
            outbound_system_prompts.append(system)
            return "ok"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=capture_groq):
            await mw.process(
                "e2e-hausa-prompt",
                "Hausa query here is long enough",
                AsyncMock(return_value="English response"),
            )

        # Exactly 2 calls: inbound (→ English) and outbound (→ Hausa).
        # Outbound must name "Hausa" and NOT say "to English".
        outbound_prompts = [p for p in outbound_system_prompts if "Hausa" in p and "to English" not in p]
        assert len(outbound_prompts) == 1, f"Expected 1 Hausa outbound prompt, got: {outbound_prompts}"
        assert "Output the translation only" in outbound_prompts[0]
        assert "drug names" in outbound_prompts[0] or "medical" in outbound_prompts[0]
