"""
The two current classifier profiles, built from each service's existing
patterns/keywords/policy (see patterns.py for where each set comes from).

These are the two profiles proven byte-for-byte equivalent to the original
code in shared/tests/test_classification_equivalence.py.
"""

from __future__ import annotations

from shared.classification import patterns as p
from shared.classification.classifier import ClassifierProfile, PatternGroup

CHATBOT_PLATFORM_PROFILE = ClassifierProfile(
    name="chatbot_platform",
    greeting=PatternGroup([p.GREETING_PATTERNS], mode="match"),
    thanks=PatternGroup([p.THANKS_PATTERNS], mode="match"),
    acknowledgment=PatternGroup([p.ACKNOWLEDGMENT_PATTERNS], mode="match"),
    farewell=PatternGroup([p.FAREWELL_PATTERNS], mode="match"),
    offtopic=PatternGroup(p.CHATBOT_PLATFORM_OFFTOPIC_PATTERNS, mode="search"),
    # domain_keywords is passed in per-call by classify_query(query, domain_keywords)
    # in the original — see adapters.classify_for_chatbot_platform.
    needs_retrieval_policy="lenient",
    detect_language=True,
    short_circuit_on_social=True,
)

PROVIDERS_RAG_PROFILE = ClassifierProfile(
    name="providers_rag",
    greeting=PatternGroup(p.PROVIDERS_RAG_GREETING_PATTERNS, mode="match"),
    thanks=PatternGroup(p.PROVIDERS_RAG_THANKS_PATTERNS, mode="search"),
    offtopic=PatternGroup(p.PROVIDERS_RAG_OFFTOPIC_PATTERNS, mode="search"),
    ambiguous=PatternGroup(p.PROVIDERS_RAG_AMBIGUOUS_PATTERNS, mode="match"),
    ambiguous_max_words=2,
    domain_keywords=p.PROVIDERS_RAG_DOMAIN_KEYWORDS,
    domain_question_patterns=PatternGroup(p.PROVIDERS_RAG_DOMAIN_QUESTION_PATTERNS, mode="search"),
    redirect_keywords=p.PROVIDERS_RAG_REDIRECT_KEYWORDS,
    needs_retrieval_policy="strict",
    strict_min_words=5,
    detect_language=False,
    short_circuit_on_social=False,
)

__all__ = ["CHATBOT_PLATFORM_PROFILE", "PROVIDERS_RAG_PROFILE"]
