"""
Thin adapters returning the exact dict shape each existing caller depends on.

These are what chatbot_platform's app/safety/query_classifier.py and
main_rag's app/providers_rag/safety.py delegate to when their respective
USE_SHARED_CLASSIFIER flag is on (both default off — see
/root/.claude/plans/splendid-conjuring-dream.md, "Milestone 3").
"""

from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional

from shared.classification.classifier import classify
from shared.classification.profiles import CHATBOT_PLATFORM_PROFILE, PROVIDERS_RAG_PROFILE


def classify_for_chatbot_platform(query: str, domain_keywords: Optional[List[str]] = None) -> Dict:
    """
    Drop-in replacement for
    chatbot_platform.app.safety.query_classifier.classify_query(query, domain_keywords).

    Returns: is_greeting, is_thanks, is_acknowledgment, is_farewell,
    is_offtopic, has_domain_relevance, needs_retrieval, detected_language.
    """
    profile = CHATBOT_PLATFORM_PROFILE
    if domain_keywords:
        profile = replace(profile, domain_keywords=frozenset(kw.lower() for kw in domain_keywords))
    return classify(query, profile)


def classify_for_providers_rag(query: str) -> Dict:
    """
    Drop-in replacement for
    app.providers_rag.safety.QueryClassifier().classify(query).

    Returns: is_greeting, is_thanks, is_offtopic, is_ambiguous,
    has_domain_relevance, is_customer_query, needs_retrieval.
    """
    return classify(query, PROVIDERS_RAG_PROFILE)


__all__ = ["classify_for_chatbot_platform", "classify_for_providers_rag"]
