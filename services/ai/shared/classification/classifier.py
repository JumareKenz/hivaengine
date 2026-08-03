"""
Shared query-classification engine.

`chatbot_platform` and `providers_rag` each hand-rolled a query classifier
that decides whether a message is a greeting, off-topic, ambiguous, etc.
They aren't cosmetic duplicates of each other — they encode two different
policies tuned for two different bots (see the table in
/root/.claude/plans/splendid-conjuring-dream.md, "Milestone 3"). This module
is one engine that reproduces both exactly, driven by an explicit
`ClassifierProfile` per service rather than a single generic "strictness"
knob that would risk guessing one of them wrong.

`profiles.py` builds the two current profiles; `adapters.py` wraps this
engine to return the exact dict shape each existing caller already expects.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Literal, Optional

from shared.classification.patterns import detect_language as _detect_language
import re


@dataclass(frozen=True)
class PatternGroup:
    """A set of patterns applied with a single, explicit match mode.

    The anchoring (e.g. a trailing `$` for a full-string match, or none for
    a prefix match) lives in the compiled pattern itself — this class only
    decides whether each pattern is applied with `.match()` (start of
    string) or `.search()` (anywhere in the string), because that also
    differs between the two source classifiers per category.
    """

    patterns: List["re.Pattern[str]"]
    mode: Literal["match", "search"]

    def any_match(self, text: str) -> bool:
        if self.mode == "match":
            return any(p.match(text) for p in self.patterns)
        return any(p.search(text) for p in self.patterns)


@dataclass(frozen=True)
class ClassifierProfile:
    """Everything needed to reproduce one service's classification behavior."""

    name: str
    greeting: PatternGroup
    thanks: PatternGroup
    offtopic: PatternGroup

    acknowledgment: Optional[PatternGroup] = None
    farewell: Optional[PatternGroup] = None

    ambiguous: Optional[PatternGroup] = None
    ambiguous_max_words: int = 2

    domain_keywords: Optional[FrozenSet[str]] = None
    domain_question_patterns: Optional[PatternGroup] = None
    redirect_keywords: Optional[FrozenSet[str]] = None

    # "lenient": chatbot_platform's formula — needs_retrieval is True unless
    #   off-topic (and a domain-keyword hit can override off-topic back to
    #   False). Greeting/thanks/acknowledgment/farewell short-circuit the
    #   rest of the checks entirely (see short_circuit_on_social below).
    # "strict": providers_rag's formula — needs_retrieval additionally
    #   requires has_domain_relevance or a query longer than
    #   strict_min_words. Every category is always computed; nothing
    #   short-circuits.
    needs_retrieval_policy: Literal["lenient", "strict"] = "lenient"
    strict_min_words: int = 5

    detect_language: bool = False

    # chatbot_platform's classify_query() returns immediately on a social
    # match, before ever checking off-topic/domain relevance — so e.g.
    # "hi, tell me a joke" is classified purely as a greeting. providers_rag
    # always computes every category independently. This flag reproduces
    # that control-flow difference rather than papering over it.
    short_circuit_on_social: bool = False


def classify(query: str, profile: ClassifierProfile) -> Dict:
    """Classify `query` per `profile`. See ClassifierProfile for semantics."""
    q = (query or "").strip()
    q_lower = q.lower()

    is_greeting = profile.greeting.any_match(q)
    is_thanks = profile.thanks.any_match(q)
    is_acknowledgment = profile.acknowledgment.any_match(q) if profile.acknowledgment else False
    is_farewell = profile.farewell.any_match(q) if profile.farewell else False
    is_social = is_greeting or is_thanks or is_acknowledgment or is_farewell

    result: Dict = {"is_greeting": is_greeting, "is_thanks": is_thanks}
    if profile.acknowledgment is not None:
        result["is_acknowledgment"] = is_acknowledgment
    if profile.farewell is not None:
        result["is_farewell"] = is_farewell
    if profile.detect_language:
        result["detected_language"] = _detect_language(q)

    if profile.short_circuit_on_social and is_social:
        result["is_offtopic"] = False
        result["has_domain_relevance"] = False
        result["needs_retrieval"] = False
        return result

    is_offtopic = profile.offtopic.any_match(q)

    is_ambiguous = False
    if profile.ambiguous is not None and len(q.split()) <= profile.ambiguous_max_words:
        is_ambiguous = profile.ambiguous.any_match(q)

    has_domain_relevance = False
    if profile.domain_keywords:
        has_domain_relevance = any(kw in q_lower for kw in profile.domain_keywords)
    if not has_domain_relevance and profile.domain_question_patterns is not None:
        has_domain_relevance = profile.domain_question_patterns.any_match(q)

    is_redirect_match = False
    if profile.redirect_keywords:
        is_redirect_match = any(kw in q_lower for kw in profile.redirect_keywords)

    if profile.needs_retrieval_policy == "lenient":
        if has_domain_relevance:
            is_offtopic = False  # domain keyword overrides off-topic
        needs_retrieval = not is_offtopic
    else:  # "strict"
        if is_redirect_match:
            is_offtopic = True  # customer/beneficiary query redirected as off-topic
        needs_retrieval = (
            not is_greeting
            and not is_thanks
            and not is_ambiguous
            and not is_offtopic
            and (has_domain_relevance or len(q.split()) > profile.strict_min_words)
        )

    result["is_offtopic"] = is_offtopic
    result["has_domain_relevance"] = has_domain_relevance
    if profile.ambiguous is not None:
        result["is_ambiguous"] = is_ambiguous
    if profile.redirect_keywords:
        result["is_customer_query"] = is_redirect_match
    result["needs_retrieval"] = needs_retrieval

    return result


__all__ = ["PatternGroup", "ClassifierProfile", "classify"]
