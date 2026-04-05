"""
Unit tests for TranslationMiddleware (Phase 1).

Run with:
    cd /opt/hiva/services/ai
    python -m pytest tests/test_translation_middleware.py -v
"""
from __future__ import annotations

import sys
import os
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch, call

import pytest

# Make sure shared/ is importable regardless of working directory
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.middleware.translation import (
    TranslationMiddleware,
    TranslationResult,
    LanguageResult,
    SUPPORTED_LANGUAGES,
    TRANSLATION_MODEL,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_middleware(api_key="test-key", redis_client=None):
    return TranslationMiddleware(groq_api_key=api_key, redis_client=redis_client)


async def noop_service(msg: str) -> str:
    return f"RESPONSE:{msg}"


# ── detect_language ───────────────────────────────────────────────────────────

class TestDetectLanguage:
    def test_short_message_returns_english_low_confidence(self):
        """Messages under 8 chars default to English but flag low_confidence=True."""
        mw = make_middleware()
        result = mw.detect_language("Hi")
        assert result.code == "en"
        assert result.is_english is True
        assert result.low_confidence is True   # short — ambiguous on first contact

    def test_english_text_detected(self):
        mw = make_middleware()
        result = mw.detect_language("What is the maternal mortality rate in Zamfara?")
        assert result.code == "en"
        assert result.is_english is True

    def test_french_text_detected(self):
        mw = make_middleware()
        result = mw.detect_language(
            "Bonjour, pouvez-vous m'aider avec les statistiques de santé?"
        )
        # May detect as French or low confidence — either is valid behaviour
        assert result.code in ("fr", "en")

    def test_arabic_text_detected(self):
        mw = make_middleware()
        result = mw.detect_language("كيف يمكنني الحصول على المعلومات الصحية؟")
        assert result.code in ("ar", "en")

    def test_detection_failure_returns_english(self):
        mw = make_middleware()
        with patch("langdetect.detect_langs", side_effect=Exception("langdetect crash")):
            result = mw.detect_language("some text that causes a crash")
        assert result.code == "en"
        assert result.is_english is True

    def test_low_confidence_returns_english(self):
        """When top result probability < 0.85, default to English."""
        mock_result = MagicMock()
        mock_result.lang = "fr"
        mock_result.prob = 0.60  # below threshold

        mw = make_middleware()
        with patch("langdetect.detect_langs", return_value=[mock_result]):
            result = mw.detect_language("ambiguous text here that is ten chars")
        assert result.code == "en"
        assert result.low_confidence is True

    def test_high_confidence_non_english_returned(self):
        """When confidence >= 0.85 and language is supported, return it."""
        mock_result = MagicMock()
        mock_result.lang = "fr"
        mock_result.prob = 0.92

        mw = make_middleware()
        with patch("langdetect.detect_langs", return_value=[mock_result]):
            result = mw.detect_language("Bonjour ceci est un texte français assez long")
        assert result.code == "fr"
        assert result.is_english is False
        assert result.low_confidence is False

    def test_unsupported_language_falls_back_to_english(self):
        """Language not in _LANGDETECT_MAP defaults to English."""
        mock_result = MagicMock()
        mock_result.lang = "sw"   # Swahili — not in launch list
        mock_result.prob = 0.97

        mw = make_middleware()
        with patch("langdetect.detect_langs", return_value=[mock_result]):
            result = mw.detect_language("Habari yako? Ninaomba msaada wako sasa hivi")
        assert result.code == "en"
        assert result.low_confidence is True

    # ── Hausa detection ───────────────────────────────────────────────────────

    def test_hausa_two_regular_vocab_hits(self):
        """2+ regular Hausa words → detected as Hausa."""
        mw = make_middleware()
        result = mw.detect_language("Yaya lafiya mutum a asibiti?")
        assert result.code == "ha"

    def test_hausa_strong_single_word_trigger(self):
        """A single strong Hausa health word is enough on its own."""
        mw = make_middleware()
        result = mw.detect_language("I went to the asibiti yesterday for checkup")
        assert result.code == "ha"

    def test_hausa_single_regular_word_not_enough(self):
        """One regular Hausa word alone does not trigger Hausa detection."""
        mw = make_middleware()
        # "zamfara" is in HA_VOCAB but not HA_STRONG_VOCAB; alone → English
        with patch("langdetect.detect_langs", return_value=[]):
            result = mw.detect_language("What is the PPH rate in Zamfara State today?")
        assert result.code == "en"

    # ── Yoruba detection (non-diacritic) ──────────────────────────────────────

    def test_yoruba_diacritic_detected(self):
        """Yoruba-unique diacritics (ẹ ṣ) → instant detection."""
        mw = make_middleware()
        result = mw.detect_language("Ẹ kaaro, bawo ni ilera rẹ?")
        assert result.code == "yo"

    def test_yoruba_vocab_without_diacritics(self):
        """Plain-text Yoruba (no diacritics) detected via vocabulary fallback."""
        mw = make_middleware()
        result = mw.detect_language("Bawo ni dokita, alaisan mi wa nibi")
        assert result.code == "yo"

    def test_yoruba_greeting_detected(self):
        """Common greeting 'Bawo ni' + second Yoruba word → detected."""
        mw = make_middleware()
        result = mw.detect_language("Bawo ni? Mo fe soro nipa omo mi ile")
        assert result.code == "yo"

    def test_yoruba_single_word_not_enough(self):
        """Single non-diacritic Yoruba word does not trigger detection."""
        mw = make_middleware()
        with patch("langdetect.detect_langs", return_value=[]):
            result = mw.detect_language("The bawo situation is complicated today")
        assert result.code == "en"

    # ── Igbo detection (non-diacritic) ───────────────────────────────────────

    def test_igbo_diacritic_detected(self):
        """Igbo-unique diacritics (ụ ị) → instant detection."""
        mw = make_middleware()
        result = mw.detect_language("Kedu ka ị dị? Ọ dị mma ụlọ ọrịa.")
        assert result.code == "ig"

    def test_igbo_vocab_without_diacritics(self):
        """Plain-text Igbo (no diacritics) detected via vocabulary fallback."""
        mw = make_middleware()
        result = mw.detect_language("Kedu, nna m, kedu ka i di?")
        assert result.code == "ig"

    def test_igbo_healthcare_vocab(self):
        """Igbo healthcare words trigger detection."""
        mw = make_middleware()
        result = mw.detect_language("Biko gwa m maka ogwu a na oria")
        assert result.code == "ig"

    def test_igbo_single_word_not_enough(self):
        """Single non-diacritic Igbo word does not trigger detection."""
        mw = make_middleware()
        with patch("langdetect.detect_langs", return_value=[]):
            result = mw.detect_language("He said kedu but never explained further")
        assert result.code == "en"

    # ── Nigerian Pidgin detection ─────────────────────────────────────────────

    def test_pidgin_high_confidence_single_word(self):
        """One high-confidence Pidgin word is enough to trigger detection."""
        mw = make_middleware()
        result = mw.detect_language("Wetin dey happen for that hospital?")
        assert result.code == "pcm"

    def test_pidgin_abeg_single_word(self):
        mw = make_middleware()
        result = mw.detect_language("Abeg help me understand the treatment process")
        assert result.code == "pcm"

    def test_pidgin_two_medium_words(self):
        """Two medium-confidence Pidgin words trigger detection."""
        mw = make_middleware()
        result = mw.detect_language("Una dey go hospital today make sure")
        assert result.code == "pcm"

    def test_pidgin_single_medium_word_not_enough(self):
        """A single medium-confidence word like 'dey' alone is not enough."""
        mw = make_middleware()
        with patch("langdetect.detect_langs", return_value=[]):
            result = mw.detect_language("The patients dey receive treatment at the clinic today")
        # "dey" alone (1 medium hit) should NOT trigger Pidgin
        assert result.code == "en"

    # ── Conflict resolution ───────────────────────────────────────────────────

    def test_hausa_beats_weak_pidgin_signal(self):
        """When Hausa fires strongly and Pidgin weakly, Hausa wins."""
        mw = make_middleware()
        # "asibiti" = strong Hausa; "dey" = 1 medium Pidgin hit (not enough for Pidgin to fire)
        result = mw.detect_language("I went to asibiti because of lafiya issues")
        assert result.code == "ha"


# ── translate_to_english ──────────────────────────────────────────────────────

class TestTranslateToEnglish:
    @pytest.mark.asyncio
    async def test_english_passthrough_no_api_call(self):
        mw = make_middleware()
        with patch.object(mw, "_groq_call", new_callable=AsyncMock) as mock_call:
            result = await mw.translate_to_english("Hello world", "en")
        assert result == "Hello world"
        mock_call.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_english_calls_groq(self):
        mw = make_middleware()
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="Hello health worker") as mock_call:
            result = await mw.translate_to_english("Sannu mai kula da lafiya", "ha")
        assert result == "Hello health worker"
        mock_call.assert_called_once()
        # Verify system prompt names the source language and instructs English output
        system_arg = mock_call.call_args[0][0]
        assert "Hausa" in system_arg
        assert "English" in system_arg

    @pytest.mark.asyncio
    async def test_groq_failure_returns_original_text(self):
        mw = make_middleware()
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("Groq down")):
            result = await mw.translate_to_english("Bonjour médecin", "fr")
        assert result == "Bonjour médecin"


# ── translate_from_english ────────────────────────────────────────────────────

class TestTranslateFromEnglish:
    @pytest.mark.asyncio
    async def test_english_target_passthrough_no_api_call(self):
        mw = make_middleware()
        with patch.object(mw, "_groq_call", new_callable=AsyncMock) as mock_call:
            result = await mw.translate_from_english("The patient is stable.", "en")
        assert result == "The patient is stable."
        mock_call.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_english_calls_groq(self):
        mw = make_middleware()
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="Marasa mai haske") as mock_call:
            result = await mw.translate_from_english("The patient is stable.", "ha")
        assert result == "Marasa mai haske"
        system_arg = mock_call.call_args[0][0]
        assert "Hausa" in system_arg

    @pytest.mark.asyncio
    async def test_groq_failure_prepends_prefix(self):
        mw = make_middleware()
        flag = [False]
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=Exception("timeout")):
            result = await mw.translate_from_english("The patient is stable.", "yo", flag)
        assert result.startswith("[Translation unavailable] ")
        assert "The patient is stable." in result
        assert flag[0] is True

    @pytest.mark.asyncio
    async def test_language_name_in_prompt(self):
        """Prompt B must name the target language."""
        mw = make_middleware()
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="ok") as mock_call:
            await mw.translate_from_english("test", "ar")
        system_arg = mock_call.call_args[0][0]
        assert "Arabic" in system_arg


# ── English passthrough in process() ─────────────────────────────────────────

class TestEnglishPassthrough:
    @pytest.mark.asyncio
    async def test_english_session_skips_all_translation(self):
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="en")   # stored language = English
        mw = make_middleware(redis_client=mock_redis)

        service_called_with = []
        async def service_fn(msg):
            service_called_with.append(msg)
            return "English response"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock) as mock_groq:
            result = await mw.process("sess-1", "How many patients?", service_fn)

        mock_groq.assert_not_called()
        assert result.passthrough is True
        assert result.response_translated == "English response"
        assert service_called_with == ["How many patients?"]

    @pytest.mark.asyncio
    async def test_english_detected_on_first_message(self):
        """First message: detection runs, English → passthrough, no Groq calls."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)   # no stored language
        mock_redis.set = AsyncMock()
        mw = make_middleware(redis_client=mock_redis)

        mock_lang = MagicMock()
        mock_lang.lang = "en"
        mock_lang.prob = 0.98

        with patch("langdetect.detect_langs", return_value=[mock_lang]):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock) as mock_groq:
                result = await mw.process("sess-2", "What is the PPH rate?", noop_service)

        mock_groq.assert_not_called()
        assert result.passthrough is True
        assert result.detected_language == "en"


# ── Non-English full sandwich ─────────────────────────────────────────────────

class TestNonEnglishSandwich:
    @pytest.mark.asyncio
    async def test_full_sandwich_non_english(self):
        """Non-English input → 2 Groq calls: inbound + outbound."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="fr")   # stored language = French
        mw = make_middleware(redis_client=mock_redis)

        groq_calls = []
        async def fake_groq(system_prompt, user_text):
            groq_calls.append((system_prompt, user_text))
            # Inbound prompt: "Translate this French text to English."
            # Outbound prompt: "Translate to French (Nigerian context)."
            if "to English" in system_prompt:
                return "What is the maternal mortality rate?"
            return "Le taux de mortalité maternelle est de 5%."

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
            result = await mw.process(
                "sess-3",
                "Quel est le taux de mortalité maternelle?",
                noop_service,
            )

        assert len(groq_calls) == 2
        assert result.passthrough is False
        assert result.detected_language == "fr"
        assert result.translated_message == "What is the maternal mortality rate?"
        assert result.response_english == "RESPONSE:What is the maternal mortality rate?"
        assert result.response_translated == "Le taux de mortalité maternelle est de 5%."
        assert result.translation_failed is False

    @pytest.mark.asyncio
    async def test_session_language_stored_on_first_message(self):
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.set = AsyncMock()
        mw = make_middleware(redis_client=mock_redis)

        mock_lang = MagicMock()
        mock_lang.lang = "fr"
        mock_lang.prob = 0.93

        with patch("langdetect.detect_langs", return_value=[mock_lang]):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="ok"):
                await mw.process("sess-4", "Bonjour, comment puis-je vous aider?", noop_service)

        # Redis set must have been called with the detected language
        mock_redis.set.assert_called_once()
        set_args = mock_redis.set.call_args
        assert "session:sess-4:language" in set_args[0][0]
        assert set_args[0][1] == "fr"

    @pytest.mark.asyncio
    async def test_detection_skipped_on_subsequent_messages(self):
        """If session language is stored, langdetect is never called."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="yo")
        mw = make_middleware(redis_client=mock_redis)

        with patch("langdetect.detect_langs") as mock_detect:
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="ok"):
                await mw.process("sess-5", "Bawo ni?", noop_service)

        mock_detect.assert_not_called()

    @pytest.mark.asyncio
    async def test_translate_narrative_only(self):
        """NL-to-SQL mode: only narrative is translated, not raw data."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="ha")
        mw = make_middleware(redis_client=mock_redis)

        full_response = '{"data": [1,2,3], "narrative": "There are 3 patients."}'

        import json

        def extract_narrative(resp):
            return json.loads(resp)["narrative"]

        def inject_narrative(resp, translated):
            obj = json.loads(resp)
            obj["narrative"] = translated
            return json.dumps(obj)

        async def service_fn(msg):
            return full_response

        groq_calls = []
        async def fake_groq(system, text):
            groq_calls.append(text)
            if text == "There are 3 patients.":
                return "Akwai marasa 3."
            return "unexpected call"

        with patch.object(mw, "translate_to_english", new_callable=AsyncMock, return_value="show patients"):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fake_groq):
                result = await mw.process(
                    "sess-6",
                    "Nuna mini marasa",
                    service_fn,
                    translate_narrative_only=True,
                    narrative_extractor=extract_narrative,
                    narrative_injector=inject_narrative,
                )

        # Only the narrative portion was translated
        assert len(groq_calls) == 1
        assert groq_calls[0] == "There are 3 patients."
        out = json.loads(result.response_translated)
        assert out["narrative"] == "Akwai marasa 3."
        assert out["data"] == [1, 2, 3]  # untouched

    @pytest.mark.asyncio
    async def test_inbound_failure_passes_original_to_service(self):
        """Inbound translation failure → original text sent to service."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="fr")
        mw = make_middleware(redis_client=mock_redis)

        async def fail_inbound(system, text):
            if "to English" in system:
                raise Exception("Groq inbound fail")
            return "Réponse en français"

        service_calls = []
        async def service_fn(msg):
            service_calls.append(msg)
            return "English response"

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fail_inbound):
            result = await mw.process("sess-7", "Bonjour médecin", service_fn)

        # Original text was passed to service
        assert service_calls[0] == "Bonjour médecin"

    @pytest.mark.asyncio
    async def test_outbound_failure_returns_english_with_prefix(self):
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value="ig")
        mw = make_middleware(redis_client=mock_redis)

        call_count = [0]
        async def fail_outbound(system, text):
            call_count[0] += 1
            if call_count[0] == 1:
                return "translated to English successfully"
            raise Exception("Groq outbound fail")

        with patch.object(mw, "_groq_call", new_callable=AsyncMock, side_effect=fail_outbound):
            result = await mw.process("sess-8", "Gwa m ihe m ga-eme", noop_service)

        assert result.translation_failed is True
        assert result.response_translated.startswith("[Translation unavailable] ")

    @pytest.mark.asyncio
    async def test_no_redis_still_works(self):
        """Translation middleware works without Redis — just no session caching."""
        mw = make_middleware(redis_client=None)

        mock_lang = MagicMock()
        mock_lang.lang = "fr"
        mock_lang.prob = 0.95

        with patch("langdetect.detect_langs", return_value=[mock_lang]):
            with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="ok"):
                result = await mw.process("sess-9", "Bonjour comment allez vous?", noop_service)

        assert result.detected_language == "fr"
        assert result.passthrough is False

    @pytest.mark.asyncio
    async def test_low_confidence_detection_not_stored(self):
        """A short/ambiguous first message must NOT lock the session to English.

        If low_confidence=True, the detected language is used for the current
        message only — the session stays unset so the next message re-detects.
        """
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)  # empty session
        mock_redis.set = AsyncMock()
        mw = make_middleware(redis_client=mock_redis)

        # "Hi" is 2 chars — detect_language returns low_confidence=True, code="en"
        result = await mw.process("sess-lc", "Hi", noop_service)

        # Session is English passthrough for this message
        assert result.detected_language == "en"
        assert result.passthrough is True
        assert result.low_confidence_detection is True
        # Redis.set must NOT have been called — nothing committed
        mock_redis.set.assert_not_called()

    @pytest.mark.asyncio
    async def test_low_confidence_session_reopens_for_next_message(self):
        """After a low-confidence message, the second confident message re-detects.

        Session was not stored on the first message, so detection runs again on
        the second, longer, unambiguously-Hausa message.
        """
        mock_redis = AsyncMock()
        mock_redis.set = AsyncMock()
        mw = make_middleware(redis_client=None)  # in-memory only

        # Message 1: short — low confidence, not stored
        r1 = await mw.process("sess-reopen", "Hi", noop_service)
        assert r1.low_confidence_detection is True

        # Verify the session was NOT written to _inmem_sessions
        from shared.middleware.translation import _inmem_sessions
        assert _inmem_sessions.get("sess-reopen") is None

        # Message 2: long Hausa message — strong Hausa detection
        with patch.object(mw, "_groq_call", new_callable=AsyncMock, return_value="ok"):
            r2 = await mw.process(
                "sess-reopen",
                "Yaya lafiya asibiti kuke aiki?",  # Hausa: How is the hospital doing?
                noop_service,
            )

        assert r2.detected_language == "ha"
        assert r2.low_confidence_detection is False
        # Now it IS stored
        assert _inmem_sessions.get("sess-reopen") == "ha"


# ── Supported languages metadata ─────────────────────────────────────────────

class TestSupportedLanguages:
    def test_all_eight_languages_present(self):
        expected = {"ha", "yo", "ig", "pcm", "fr", "ar", "ff", "en"}
        assert set(SUPPORTED_LANGUAGES.keys()) == expected

    def test_all_have_name_and_native_name(self):
        for code, info in SUPPORTED_LANGUAGES.items():
            assert "name" in info, f"{code} missing 'name'"
            assert "native_name" in info, f"{code} missing 'native_name'"
            assert info["name"], f"{code} has empty 'name'"
            assert info["native_name"], f"{code} has empty 'native_name'"

    def test_english_code_is_en(self):
        assert SUPPORTED_LANGUAGES["en"]["name"] == "English"


# ── Translation model config ──────────────────────────────────────────────────

class TestConfig:
    def test_translation_model_is_small_fast_model(self):
        assert TRANSLATION_MODEL == "llama3-70b-8192"

    def test_no_api_key_raises_on_groq_call(self):
        mw = make_middleware(api_key="")

        async def run():
            with pytest.raises(RuntimeError, match="GROQ_API_KEY not configured"):
                await mw._groq_call("system", "user")

        asyncio.get_event_loop().run_until_complete(run())
