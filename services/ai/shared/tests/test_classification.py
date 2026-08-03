"""
Engine-level tests for shared.classification.classifier — independent of
the equivalence battery in test_classification_equivalence.py, which proves
parity with the two original implementations. These test the engine's
building blocks directly: PatternGroup match/search modes, the "lenient" vs
"strict" needs_retrieval policies, and language detection.
"""

import re

from shared.classification.classifier import ClassifierProfile, PatternGroup, classify
from shared.classification.patterns import detect_language


def test_pattern_group_match_mode_requires_start_anchor_in_pattern():
    group = PatternGroup([re.compile(r"^hi$", re.IGNORECASE)], mode="match")
    assert group.any_match("hi") is True
    assert group.any_match("hi there") is False  # pattern's own $ anchor, not the mode, enforces this


def test_pattern_group_search_mode_matches_anywhere():
    group = PatternGroup([re.compile(r"\bthanks\b", re.IGNORECASE)], mode="search")
    assert group.any_match("thanks") is True
    assert group.any_match("ok thanks a lot") is True
    assert group.any_match("thankful") is False  # \b boundary


def _minimal_profile(**overrides) -> ClassifierProfile:
    defaults = dict(
        name="test",
        greeting=PatternGroup([re.compile(r"^hi$", re.IGNORECASE)], mode="match"),
        thanks=PatternGroup([re.compile(r"\bthanks\b", re.IGNORECASE)], mode="search"),
        offtopic=PatternGroup([re.compile(r"\bweather\b", re.IGNORECASE)], mode="search"),
    )
    defaults.update(overrides)
    return ClassifierProfile(**defaults)


def test_lenient_policy_refuses_offtopic_and_allows_everything_else():
    profile = _minimal_profile(needs_retrieval_policy="lenient")
    assert classify("what's the weather", profile)["needs_retrieval"] is False
    assert classify("how do I do X", profile)["needs_retrieval"] is True


def test_lenient_policy_domain_keyword_overrides_offtopic():
    profile = _minimal_profile(
        needs_retrieval_policy="lenient",
        domain_keywords=frozenset({"claim"}),
    )
    result = classify("what's the weather for my claim", profile)
    assert result["is_offtopic"] is False
    assert result["has_domain_relevance"] is True
    assert result["needs_retrieval"] is True


def test_lenient_policy_short_circuits_on_social_before_offtopic_check():
    profile = _minimal_profile(needs_retrieval_policy="lenient", short_circuit_on_social=True)
    # Contains an off-topic word, but a greeting short-circuits before it's ever checked.
    result = classify("hi", profile)
    assert result["is_greeting"] is True
    assert result["is_offtopic"] is False
    assert result["needs_retrieval"] is False


def test_strict_policy_refuses_without_domain_relevance_or_length():
    profile = _minimal_profile(
        needs_retrieval_policy="strict",
        domain_keywords=frozenset({"claim"}),
        strict_min_words=5,
    )
    assert classify("short query", profile)["needs_retrieval"] is False
    assert classify("a question about my claim", profile)["needs_retrieval"] is True
    long_no_domain = "one two three four five six seven"
    assert classify(long_no_domain, profile)["needs_retrieval"] is True


def test_strict_policy_redirect_keyword_forces_offtopic():
    profile = _minimal_profile(
        needs_retrieval_policy="strict",
        redirect_keywords=frozenset({"my coverage"}),
    )
    result = classify("what about my coverage", profile)
    assert result["is_customer_query"] is True
    assert result["is_offtopic"] is True
    assert result["needs_retrieval"] is False


def test_strict_policy_ambiguous_short_query():
    profile = _minimal_profile(
        needs_retrieval_policy="strict",
        ambiguous=PatternGroup([re.compile(r"^it$", re.IGNORECASE)], mode="match"),
    )
    assert classify("it", profile)["is_ambiguous"] is True
    assert classify("it is a long enough sentence", profile)["is_ambiguous"] is False


def test_optional_keys_omitted_when_not_configured():
    profile = _minimal_profile(needs_retrieval_policy="lenient")
    result = classify("hi", profile)
    assert "is_ambiguous" not in result
    assert "is_customer_query" not in result
    assert "is_acknowledgment" not in result
    assert "is_farewell" not in result
    assert "detected_language" not in result


def test_detect_language_hausa_vs_english():
    assert detect_language("sannu, ina kwana") == "ha"
    assert detect_language("hello, how are you") == "en"
