"""
Shared query-classification engine and per-service profiles/adapters.

    from shared.classification.adapters import classify_for_chatbot_platform

See classifier.py's module docstring for what this reproduces and why, and
/root/.claude/plans/splendid-conjuring-dream.md ("Milestone 3") for scope
and the equivalence-testing strategy that makes this safe to adopt.
"""

from shared.classification.classifier import ClassifierProfile, PatternGroup, classify
from shared.classification.profiles import CHATBOT_PLATFORM_PROFILE, PROVIDERS_RAG_PROFILE

__all__ = [
    "classify",
    "ClassifierProfile",
    "PatternGroup",
    "CHATBOT_PLATFORM_PROFILE",
    "PROVIDERS_RAG_PROFILE",
]
