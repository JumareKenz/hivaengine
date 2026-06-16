"""
Translation middleware for HIVA chat services.

Wraps any chat service with a detect → translate → process → translate back sandwich.
English input is a passthrough — zero extra Groq calls.
"""
from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

import aiohttp

# ── In-process session language fallback ──────────────────────────────────────
# Used when Redis is unavailable (redis_client=None). Bounded LRU so it doesn't
# grow unbounded in long-running processes. Keyed by session_id.
_MAX_INMEM_SESSIONS = 2048

class _LRUCache:
    """Thread-safe enough for asyncio single-threaded event loop."""
    def __init__(self, maxsize: int):
        self._store: OrderedDict = OrderedDict()
        self._max = maxsize

    def get(self, key: str) -> Optional[str]:
        if key not in self._store:
            return None
        self._store.move_to_end(key)
        return self._store[key]

    def set(self, key: str, value: str) -> None:
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = value
        if len(self._store) > self._max:
            self._store.popitem(last=False)

_inmem_sessions: _LRUCache = _LRUCache(_MAX_INMEM_SESSIONS)

logger = logging.getLogger("hiva.translation")

# ── Supported languages ───────────────────────────────────────────────────────

SUPPORTED_LANGUAGES: dict[str, dict[str, str]] = {
    "ha":  {"name": "Hausa",          "native_name": "Harshen Hausa"},
    "yo":  {"name": "Yoruba",         "native_name": "Èdè Yorùbá"},
    "ig":  {"name": "Igbo",           "native_name": "Asụsụ Igbo"},
    "pcm": {"name": "Nigerian Pidgin", "native_name": "Naijá"},
    "fr":  {"name": "French",         "native_name": "Français"},
    "ar":  {"name": "Arabic",         "native_name": "العربية"},
    "ff":  {"name": "Fulfulde",       "native_name": "Fulfulde"},
    "en":  {"name": "English",        "native_name": "English"},
}

_CONFIDENCE_THRESHOLD = 0.85
_SHORT_MESSAGE_LENGTH = 8

# langdetect is reliable only for European languages; we use it as a last-resort
# fallback for French/English after exhausting script and vocabulary signals.
_LANGDETECT_RELIABLE: dict[str, str] = {"fr": "fr", "en": "en"}

# ── Multi-strategy detection signals ─────────────────────────────────────────
#
# Strategy order (each is O(n) in text length, total <2ms):
#   1. Arabic Unicode block  → ar
#   2. Fulfulde diacritics   → ff   (ɗ ŋ ɓ ƴ — unique to Fula orthography)
#   3. Yoruba-unique diacritics → yo  (ẹ ṣ — not present in other Nigerian langs)
#   4. Igbo-unique diacritics   → ig  (ụ ị — not present in other Nigerian langs)
#   5. Hausa vocabulary      → ha   (health-domain + everyday words distinctive to Hausa)
#   6. Nigerian Pidgin vocab → pcm  (split: high-confidence 1-hit; medium 2-hit)
#   7. Yoruba vocabulary     → yo   (non-diacritic fallback for mobile/transliterated input)
#   8. Igbo vocabulary       → ig   (non-diacritic fallback for mobile/transliterated input)
#   9. langdetect fallback   → fr / en (the only two it handles correctly)

_FF_CHARS  = frozenset("ɗŋɓƴɗŊɓƳ")
_YO_CHARS  = frozenset("ẹọṣẸỌṢ")   # ọ alone is shared with Igbo, but ẹ/ṣ are Yoruba-only
_YO_UNIQUE = frozenset("ẹṣẸṢ")     # strictly Yoruba-only diacritics
_IG_CHARS  = frozenset("ụịṅỤỊ")    # strictly Igbo-only diacritics

# Hausa vocabulary — health context + common everyday words distinctive to Hausa.
# Morphological variants (lafiyar, lafiyarku) are included alongside base forms.
# Words that appear in English/French are excluded to prevent false positives.
_HA_VOCAB = frozenset({
    # Health / medical
    "lafiya", "lafiyar", "lafiyarku", "haihuwa", "asibiti", "mahaifa",
    "mafitsari", "likita", "marasa", "ciwon", "zubar", "jini", "juna", "haihu",
    # Medicine / treatment morphological family (magani = medicine, inflected forms)
    "magani", "maganin", "maganinsa", "maganinshi", "maganinta", "maganinku",
    # Geography / admin (Hausa-speaking states/regions)
    "jihar", "zamfara", "sokoto", "kaduna", "adamawa",
    "katsina", "bauchi", "gombe", "yobe", "borno", "jigawa",
    # Common everyday Hausa — 4+ chars only to avoid French/English collision
    "yaya", "nawa", "adadin", "taimaka",
    "wata", "mutum", "gida", "aiki", "wannan", "wanne",
    "bayan", "kula", "biyu", "sanin", "mene", "suka", "zai",
    # Hausa-specific particles and verbs — 3 chars minimum, not English/French
    "ake", "kuke", "sai", "iya", "yan",
    # Dialectal / variant forms common in user input
    "taya",   # dialectal variant of "yaya" (how)
})
_HA_MIN_HITS = 2  # require at least 2 matches to avoid false positives
# Single-word triggers: terms so distinctive they need only 1 hit, and fire even
# on short messages (checked before the short-message length guard).
_HA_STRONG_VOCAB = frozenset({
    # Health / medical
    "asibiti", "haihuwa", "mahaifa", "mafitsari", "lafiyar", "lafiyarku",
    "magani",   # medicine/treatment
    # Common Hausa question particles (appear in almost every health query)
    "mene",     # "what" — "mene ne PPH?", "mene ne magani?"
    "menene",   # full form of mene ne
    # Greetings — short but unambiguously Hausa
    "barka",    # hello / congratulations
    "sannu",    # hi / greetings
})

# Nigerian Pidgin — split by confidence level to reduce false positives.
# High-confidence: a single occurrence is unambiguous (never appear in English/Hausa).
# Medium-confidence: require 2+ hits since individual words can appear in other contexts.
_PCM_VOCAB_HIGH = frozenset({
    "abeg", "wahala", "naija", "wetin", "comot", "oga",
})
_PCM_VOCAB_MED = frozenset({
    "una", "dey", "sabi", "pikin", "wey", "chop", "sef", "nah", "sha",
})
_PCM_MIN_HIGH = 1   # one high-confidence word → Pidgin
_PCM_MIN_MED  = 2   # two medium-confidence words → Pidgin

# Yoruba vocabulary — non-diacritic fallback.
# Most mobile users type without diacritics (ẹ→e, ọ→o, ṣ→s).
# Words chosen to be distinctive: appear in Yoruba but not English/Hausa/Igbo.
_YO_VOCAB = frozenset({
    # Greetings / daily speech
    "bawo", "kaaro", "kaasan", "ekaro", "ekaaro", "ekasan", "odabo",
    "pele", "dide", "joko", "rora", "eyin",
    # Family / community
    "omo", "ile", "ilu", "oja", "ebi", "agba", "olopa",
    # Healthcare
    "dokita", "egbogi", "alaisan", "bimo",
    # States / cities / identity
    "osun", "ogun", "ekiti", "oyo", "ibadan", "eko", "yoruba",
    # Distinctive pronouns / particles
    "ninu", "lori", "lati", "nibo", "ewo", "tani", "kini",
})
_YO_VOCAB_MIN_HITS = 2

# Igbo vocabulary — non-diacritic fallback.
# Chosen to be distinctive and not overlap with English, Hausa, or Yoruba.
_IG_VOCAB = frozenset({
    # Greetings / everyday
    "ndewo", "nnoo", "kedu", "daalu", "biko", "daalụ",
    # Family / people
    "nna", "nne", "ndi", "onye", "umu", "oha", "mmadu",
    # Healthcare
    "ogwu", "oria", "dibia", "ulo", "ogwugwu",
    # States / identity
    "anambra", "enugu", "imo", "abia", "igbo", "ebonyi",
    # Distinctive verbs / particles
    "gwa", "bia", "nke", "eze", "oji", "obi", "ihe", "obodo",
})
_IG_VOCAB_MIN_HITS = 2

# ── Translation Groq model ────────────────────────────────────────────────────

TRANSLATION_MODEL = "openai/gpt-oss-120b"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"  # Points to Groq

# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class LanguageResult:
    code: str
    name: str
    confidence: float
    is_english: bool
    low_confidence: bool = False


@dataclass
class TranslationResult:
    session_id: str
    detected_language: str
    original_message: str
    translated_message: str        # English — for internal logging
    response_english: str          # English response — for logging
    response_translated: str       # What the user sees
    translation_failed: bool = False
    low_confidence_detection: bool = False
    passthrough: bool = False      # True when no translation happened


# ── Core middleware ───────────────────────────────────────────────────────────

class TranslationMiddleware:
    """
    Language translation sandwich for HIVA chat services.

    Usage::

        mw = TranslationMiddleware(groq_api_key="...", redis_client=redis)
        result = await mw.process(
            session_id="abc123",
            user_message="Yaya lafiyar ku?",
            service_fn=lambda msg: rag_service.query(msg, org_id),
        )
        return result.response_translated
    """

    def __init__(
        self,
        groq_api_key: str,
        redis_client=None,          # optional aioredis.Redis instance
        session_ttl: int = 3600,    # seconds — should match service session TTL
        groq_base_url: str = GROQ_BASE_URL,
    ):
        self._api_key = groq_api_key
        self._redis = redis_client
        self._session_ttl = session_ttl
        self._groq_base_url = groq_base_url

    # ── Language detection ────────────────────────────────────────────────────

    def detect_language(self, text: str) -> LanguageResult:
        """
        Detect language using a multi-strategy pipeline (CPU-only, <5ms, no API call).
        Never raises — returns English on any failure.

        Strategy order:
          1. Arabic Unicode block
          2. Fulfulde-unique diacritics (ɗ ŋ ɓ ƴ)
          3. Yoruba-unique diacritics (ẹ ṣ)
          4. Igbo-unique diacritics (ụ ị)
          5. Hausa vocabulary (strong single-word trigger, or 2+ regular hits)
          6. Nigerian Pidgin vocabulary (1 high-confidence word, or 2 medium-confidence)
          7. Yoruba vocabulary — non-diacritic fallback (2+ hits)
          8. Igbo vocabulary — non-diacritic fallback (2+ hits)
          9. langdetect fallback (reliable only for French / English)
        """
        # ── Strong-vocab pre-check (fires even on short messages) ───────────────
        # Run before the length guard so "barka", "sannu", "mene" etc. are never
        # swallowed by the short-message ambiguity heuristic.
        try:
            import re as _pre_re
            _pre_words = frozenset(
                _pre_re.sub(r"[^\w]", "", w) for w in text.lower().split()
            )
            if _pre_words & _HA_STRONG_VOCAB:
                return LanguageResult(
                    code="ha", name="Hausa", confidence=0.92,
                    is_english=False, low_confidence=False,
                )
        except Exception:
            pass

        if len(text.strip()) < _SHORT_MESSAGE_LENGTH:
            # Short messages are ambiguous on first contact; flag low confidence
            # so the caller can prefer any stored session language over this result.
            return LanguageResult(
                code="en", name="English", confidence=0.5,
                is_english=True, low_confidence=True,
            )

        try:
            return self._multi_strategy_detect(text)
        except Exception as exc:
            logger.warning(
                "translation_failure session=unknown lang=unknown point=detection error=%s",
                type(exc).__name__,
            )
            return LanguageResult(code="en", name="English", confidence=0.0, is_english=True)

    def _multi_strategy_detect(self, text: str) -> LanguageResult:
        """Inner detection logic — may raise; caller catches."""

        def _result(code: str, confidence: float = 0.95) -> LanguageResult:
            info = SUPPORTED_LANGUAGES.get(code, {"name": "Unknown", "native_name": ""})
            return LanguageResult(
                code=code,
                name=info["name"],
                confidence=confidence,
                is_english=(code == "en"),
                low_confidence=False,
            )

        # ── 1. Arabic script ─────────────────────────────────────────────────
        if any("\u0600" <= c <= "\u06ff" for c in text):
            return _result("ar")

        # ── 2. Fulfulde diacritics ───────────────────────────────────────────
        if any(c in _FF_CHARS for c in text):
            return _result("ff")

        # ── 3. Yoruba-unique diacritics (ẹ ṣ) ───────────────────────────────
        if any(c in _YO_UNIQUE for c in text):
            return _result("yo")

        # ── 4. Igbo-unique diacritics (ụ ị) ─────────────────────────────────
        if any(c in _IG_CHARS for c in text):
            return _result("ig")

        # ── 5–8. Vocabulary matching on lowercased word tokens ───────────────
        # Strip punctuation so "una?" matches "una", "abeg!" matches "abeg".
        import re as _re
        words = frozenset(_re.sub(r"[^\w]", "", w) for w in text.lower().split())

        # ── 5. Hausa ─────────────────────────────────────────────────────────
        # A single very distinctive health word is enough; otherwise need 2+.
        ha_strong = words & _HA_STRONG_VOCAB
        ha_hits   = len(words & _HA_VOCAB)
        ha_fires  = bool(ha_strong) or ha_hits >= _HA_MIN_HITS

        # ── 6. Nigerian Pidgin ────────────────────────────────────────────────
        pcm_high  = len(words & _PCM_VOCAB_HIGH)
        pcm_med   = len(words & _PCM_VOCAB_MED)
        pcm_fires = pcm_high >= _PCM_MIN_HIGH or pcm_med >= _PCM_MIN_MED

        # ── 7. Yoruba vocab (non-diacritic) ──────────────────────────────────
        yo_hits  = len(words & _YO_VOCAB)
        yo_fires = yo_hits >= _YO_VOCAB_MIN_HITS

        # ── 8. Igbo vocab (non-diacritic) ────────────────────────────────────
        ig_hits  = len(words & _IG_VOCAB)
        ig_fires = ig_hits >= _IG_VOCAB_MIN_HITS

        # Resolve conflicts: pick the language with the most hits.
        scores = {}
        if ha_fires:
            scores["ha"]  = ha_hits + (3 if ha_strong else 0)
        if pcm_fires:
            scores["pcm"] = pcm_high * 3 + pcm_med
        if yo_fires:
            scores["yo"]  = yo_hits
        if ig_fires:
            scores["ig"]  = ig_hits

        if scores:
            winner = max(scores, key=scores.__getitem__)
            return _result(winner, confidence=0.88)

        # ── 9. langdetect for European languages (French / English) ──────────
        try:
            from langdetect import detect_langs  # type: ignore
            results = detect_langs(text)
            if results:
                top = results[0]
                mapped = _LANGDETECT_RELIABLE.get(top.lang)
                if mapped and float(top.prob) >= _CONFIDENCE_THRESHOLD:
                    return _result(mapped, confidence=float(top.prob))
        except Exception:
            pass

        # ── 10. Default to English ────────────────────────────────────────────
        return LanguageResult(
            code="en", name="English", confidence=0.5,
            is_english=True, low_confidence=True,
        )

    # ── Session language storage ──────────────────────────────────────────────
    #
    # Values stored in Redis / in-memory can be plain ("ha") or locked ("locked:ha").
    # Locked means the user explicitly selected the language via the PUT endpoint;
    # auto-detection will never override it.  Plain means auto-detected.

    async def _get_session_language(self, session_id: str) -> tuple[Optional[str], bool]:
        """Return (lang_code, is_locked) or (None, False) if not set.

        is_locked=True means the user explicitly chose this language via the
        PUT /languages/session endpoint — auto-detection will not override it.

        Checks Redis first (if available), then falls back to in-process LRU
        cache for services that run without Redis (e.g. clinical_pph).
        """
        if not session_id:
            return None, False
        raw: Optional[str] = None
        if self._redis:
            try:
                key = f"session:{session_id}:language"
                raw = await self._redis.get(key)
            except Exception as exc:
                logger.debug("Redis get failed for session language: %s", exc)
        if raw is None:
            raw = _inmem_sessions.get(session_id)
        if raw is None:
            return None, False
        if raw.startswith("locked:"):
            return raw[len("locked:"):], True
        return raw, False

    async def _set_session_language(
        self, session_id: str, lang_code: str, *, locked: bool = False
    ) -> None:
        """Persist language for session.

        locked=True marks the value as user-selected; subsequent auto-detection
        will not overwrite it.

        Writes to Redis if available, always writes to in-process LRU cache
        so services without Redis still remember the session language.
        """
        if not session_id:
            return
        stored = f"locked:{lang_code}" if locked else lang_code
        _inmem_sessions.set(session_id, stored)   # always write in-process
        if self._redis:
            try:
                key = f"session:{session_id}:language"
                await self._redis.set(key, stored, ex=self._session_ttl)
            except Exception as exc:
                logger.debug("Redis set failed for session language: %s", exc)

    # ── Groq translation calls ────────────────────────────────────────────────

    def _log_failure(
        self,
        *,
        session_id: str,
        detected_language: str,
        failure_point: str,   # "detection" | "inbound" | "outbound" | "groq_unavailable"
        error: Exception,
    ) -> None:
        """
        Log translation failure with metadata only — never logs message content.
        """
        logger.warning(
            "translation_failure session=%s lang=%s point=%s error=%s",
            session_id,
            detected_language,
            failure_point,
            type(error).__name__,
        )

    async def translate_to_english(
        self, text: str, source_lang: str, *, session_id: str = ""
    ) -> str:
        """
        Translate text to English using Groq (Prompt A).
        Returns original text immediately if source_lang is 'en'.
        Returns original text on failure — never raises.
        """
        if source_lang == "en":
            return text

        lang_info = SUPPORTED_LANGUAGES.get(source_lang, {})
        language_name = lang_info.get("name", source_lang)

        system_prompt = (
            f"Translate this {language_name} text to English. "
            "Output the translation only — no explanations, no labels. "
            "Preserve meaning precisely. "
            "Keep health/medical terms, drug names, and dosages accurate and unchanged. "
            "If a word or phrase is already in English, keep it as-is. "
            "Nigerian users often code-switch between their language and English — "
            "translate only the non-English portions and leave English words untouched."
        )
        try:
            return await self._groq_call(system_prompt, text)
        except Exception as exc:
            self._log_failure(
                session_id=session_id,
                detected_language=source_lang,
                failure_point="inbound",
                error=exc,
            )
            return text

    async def translate_from_english(
        self,
        text: str,
        target_lang: str,
        translation_failed_flag: list[bool] | None = None,
        *,
        session_id: str = "",
    ) -> str:
        """
        Translate English text to target_lang using Groq (Prompt B).
        Returns text immediately if target_lang is 'en'.
        Returns English with prefix on failure — never raises.
        """
        if target_lang == "en":
            return text

        lang_info = SUPPORTED_LANGUAGES.get(target_lang, {})
        language_name = lang_info.get("name", target_lang)

        # Language-specific orthography instructions so the model uses correct script/diacritics.
        _ORTHO: dict[str, str] = {
            "yo":  "Use standard Yoruba orthography with diacritics (ẹ, ọ, ṣ) where required.",
            "ig":  "Use standard Igbo orthography with diacritics (ụ, ị, ọ) where required.",
            "pcm": "Use Nigerian Pidgin (Naijá) — not Ghanaian or Cameroon Pidgin.",
        }
        ortho_note = _ORTHO.get(target_lang, "")

        system_prompt = (
            f"Translate to {language_name} (Nigerian context). "
            "Output the translation only — no explanations, no labels. "
            "Preserve meaning precisely. "
            "Keep drug names, medical dosages, numbers, and clinical terms exactly as written. "
            "Natural, conversational tone. "
            + (ortho_note + " " if ortho_note else "")
            + "If a phrase has no good translation, keep the English original."
        )
        try:
            return await self._groq_call(system_prompt, text)
        except Exception as exc:
            self._log_failure(
                session_id=session_id,
                detected_language=target_lang,
                failure_point="outbound",
                error=exc,
            )
            if translation_failed_flag is not None:
                translation_failed_flag[0] = True
            return "[Translation unavailable] " + text

    async def _groq_call(self, system_prompt: str, user_text: str) -> str:
        """Single Groq API call for translation. Raises on failure."""
        if not self._api_key:
            raise RuntimeError("GROQ_API_KEY not configured for translation middleware")

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": TRANSLATION_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_text},
            ],
            "temperature": 0.0,
            "max_tokens": 1024,
        }

        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{self._groq_base_url}/chat/completions",
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Groq translation error {resp.status}: {body}")
                data = await resp.json()
                return data["choices"][0]["message"]["content"]

    # ── Orchestration ─────────────────────────────────────────────────────────

    async def process(
        self,
        session_id: str,
        user_message: str,
        service_fn: Callable[[str], Awaitable[str]],
        translate_narrative_only: bool = False,
        narrative_extractor: Optional[Callable[[str], str]] = None,
        narrative_injector: Optional[Callable[[str, str], str]] = None,
    ) -> TranslationResult:
        """
        Full translation sandwich.

        Parameters
        ----------
        session_id : str
            Session identifier for language caching.
        user_message : str
            Raw user input (any language).
        service_fn : async callable str → str
            The core service call. Receives English input, returns English output.
        translate_narrative_only : bool
            For NL-to-SQL: only translate the narrative/summary portion.
            Requires narrative_extractor and narrative_injector to be provided.
        narrative_extractor : optional callable str → str
            Pulls the narrative text out of a structured response string.
        narrative_injector : optional callable (full_response, translated_narrative) → str
            Puts the translated narrative back into the structured response.

        Returns
        -------
        TranslationResult
        """
        translation_failed = [False]  # mutable flag passed to translate_from_english
        low_confidence = False

        # ── Step 1: resolve session language ─────────────────────────────────
        lang_code, _is_locked = await self._get_session_language(session_id)

        if lang_code is None:
            # No language stored yet — detect from current message.
            lang_result = self.detect_language(user_message)
            lang_code = lang_result.code
            low_confidence = lang_result.low_confidence
            if not low_confidence:
                # Only commit confident detections.  A short or ambiguous first
                # message (e.g. "Hi", "Ok") would lock the session to English
                # before the user has a chance to send a meaningful query or use
                # the language-selection dropdown.
                await self._set_session_language(session_id, lang_code)
            # If low_confidence: lang_code is used for this message only;
            # session stays unset so the next message triggers fresh detection.
        # else: use stored language — selected or auto-detected earlier.
        # _is_locked=True means user explicitly chose via PUT endpoint; we
        # always honour the stored code regardless of what language we see
        # in the current message (the architecture already ensures this since
        # detection is only called when lang_code is None above).

        # ── Step 2: English passthrough ───────────────────────────────────────
        if lang_code == "en":
            response_english = await service_fn(user_message)
            return TranslationResult(
                session_id=session_id,
                detected_language="en",
                original_message=user_message,
                translated_message=user_message,
                response_english=response_english,
                response_translated=response_english,
                translation_failed=False,
                low_confidence_detection=low_confidence,
                passthrough=True,
            )

        # ── Step 3: translate user message to English ─────────────────────────
        translated_message = await self.translate_to_english(
            user_message, lang_code, session_id=session_id
        )

        # ── Step 4: call service with English input ───────────────────────────
        response_english = await service_fn(translated_message)

        # ── Step 5: translate response back to user language ─────────────────
        if translate_narrative_only and narrative_extractor and narrative_injector:
            narrative = narrative_extractor(response_english)
            translated_narrative = await self.translate_from_english(
                narrative, lang_code, translation_failed, session_id=session_id
            )
            response_translated = narrative_injector(response_english, translated_narrative)
        else:
            response_translated = await self.translate_from_english(
                response_english, lang_code, translation_failed, session_id=session_id
            )

        return TranslationResult(
            session_id=session_id,
            detected_language=lang_code,
            original_message=user_message,
            translated_message=translated_message,
            response_english=response_english,
            response_translated=response_translated,
            translation_failed=translation_failed[0],
            low_confidence_detection=low_confidence,
            passthrough=False,
        )
