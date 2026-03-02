"""
Query classifier: greeting, off-topic, and domain relevance detection.
Adapted from providers_rag/safety.py QueryClassifier.
"""

import re
from typing import Dict, List, Optional


GREETING_PATTERNS = re.compile(
    r"^(hi|hello|hey|good\s*(morning|afternoon|evening)|howdy|greetings|sup|yo|hiya)\b",
    re.IGNORECASE,
)

THANKS_PATTERNS = re.compile(
    r"^(thanks?|thank\s*you|thx|cheers|appreciate|grateful)\b",
    re.IGNORECASE,
)

OFFTOPIC_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\b(weather|forecast|rain|temperature)\b",
        r"\b(football|soccer|basketball|cricket|sport)\b",
        r"\b(stock|crypto|bitcoin|investment|forex)\b",
        r"\b(movie|film|music|song|celebrity)\b",
        r"\b(recipe|cook|food|restaurant)\b",
        r"\b(joke|funny|laugh|humor)\b",
        r"\b(news|politics|election|president)\b",
        r"\b(game|gaming|playstation|xbox)\b",
        r"\b(travel|vacation|hotel|flight)\b",
        r"\bwrite\s+(me\s+)?(a\s+)?(poem|story|essay|code)\b",
    ]
]


def classify_query(query: str, domain_keywords: Optional[List[str]] = None) -> Dict:
    """
    Classify a user query for routing.

    Returns dict with keys:
        is_greeting, is_thanks, is_offtopic, has_domain_relevance, needs_retrieval
    """
    q = query.strip()

    result = {
        "is_greeting": bool(GREETING_PATTERNS.match(q)),
        "is_thanks": bool(THANKS_PATTERNS.match(q)),
        "is_offtopic": False,
        "has_domain_relevance": False,
        "needs_retrieval": True,
    }

    if result["is_greeting"] or result["is_thanks"]:
        result["needs_retrieval"] = False
        return result

    # Check off-topic
    for pat in OFFTOPIC_PATTERNS:
        if pat.search(q):
            result["is_offtopic"] = True
            result["needs_retrieval"] = False
            break

    # Check domain relevance against provided keywords
    if domain_keywords:
        q_lower = q.lower()
        for kw in domain_keywords:
            if kw.lower() in q_lower:
                result["has_domain_relevance"] = True
                result["is_offtopic"] = False  # domain keyword overrides off-topic
                result["needs_retrieval"] = True
                break

    return result
