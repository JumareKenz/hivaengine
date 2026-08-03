"""
Query classifier: greeting, off-topic, and domain relevance detection.
Adapted from providers_rag/safety.py QueryClassifier.
"""

import re
from typing import Dict, List, Optional


GREETING_PATTERNS = re.compile(
    r"^(hi|hello|hey|good\s*(morning|afternoon|evening)|howdy|greetings|sup|yo|hiya"
    # Hausa greetings
    r"|sannu(\s*da\s*zuwa)?|barka(\s*da\s*(safe|rana|yamma|dare))?|ina\s*(kwana|wuni|yini|ranka)|assalamu?\s*alaikum|wa\s*alaikum\s*salam)\b",
    re.IGNORECASE,
)

# Matches "thank you", "okay thank you", "ok thanks", "alright, thanks!", etc.
THANKS_PATTERNS = re.compile(
    r"^(okay|ok|alright|sure|great|perfect|wonderful|excellent|cool|noted|got\s*it|sounds?\s*good)?"
    r"\s*[,.]?\s*(thanks?(\s*a\s*(lot|bunch|million))?|thank\s*you(\s*so\s*much|\s*very\s*much)?|thx|cheers|appreciate\s*(it|that)|grateful"
    # Hausa thanks
    r"|na?\s*gode(\s*da\s*yawa)?|madalla|na\s*godewa)\s*[.!?]?$",
    re.IGNORECASE,
)

# Standalone acknowledgments with no question — "okay", "got it", "understood", etc.
ACKNOWLEDGMENT_PATTERNS = re.compile(
    r"^(okay|ok|o\.?k\.?|alright|sure|got\s*it|understood|noted|sounds?\s*good|great|perfect|cool|nice|good\s*to\s*know|i\s*see"
    # Hausa acknowledgments
    r"|to+h?|lafiya|na\s*ji|an\s*ji)\s*[.!?]?$",
    re.IGNORECASE,
)

FAREWELL_PATTERNS = re.compile(
    r"^(bye|bye[-\s]?bye|goodbye|good[-\s]?night|good[-\s]?day|see\s*you(\s*later|\s*soon)?|take\s*care|have\s*a\s*(good|great|nice)\s*(day|one)|until\s*next\s*time|ciao|cheerio|ttyl?"
    # Hausa farewells
    r"|sai\s*(an?\s*jima|gobe|yamma|wata\s*rana|anjima)|ma.?assalama|Allah\s*ya\s*kiyaye)\s*[.!?]?$",
    re.IGNORECASE,
)

_HAUSA_WORDS = re.compile(
    r"\b(sannu|nagode|na\s*gode|madalla|sai\s*an\s*jima|lafiya|menene|wane|yaya|ina|taya|ta\s*yaya|"
    r"don\s*me|wa|waye|yaushe|ina\s*za|za\s*a|ana|akan|abin|cikin|daga|zuwa|akan|tare|don|kuma|amma|"
    r"ko|ko\s*da|kamar|wadanne|wanda|wacce|wadanda|mene)\b",
    re.IGNORECASE,
)


def detect_language(text: str) -> str:
    """Return 'ha' for Hausa, 'en' for English (default)."""
    return "ha" if _HAUSA_WORDS.search(text) else "en"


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
        is_greeting, is_thanks, is_acknowledgment, is_farewell,
        is_offtopic, has_domain_relevance, needs_retrieval

    When settings.USE_SHARED_CLASSIFIER is True, delegates to
    shared.classification.adapters.classify_for_chatbot_platform instead of
    running the logic below — proven to return an identical dict in
    shared/tests/test_classification_equivalence.py. Imported lazily so the
    default (flag off) path has no dependency on shared.classification.
    """
    from app.core.config import settings

    if settings.USE_SHARED_CLASSIFIER:
        from shared.classification.adapters import classify_for_chatbot_platform

        return classify_for_chatbot_platform(query, domain_keywords)

    q = query.strip()

    result = {
        "is_greeting": bool(GREETING_PATTERNS.match(q)),
        "is_thanks": bool(THANKS_PATTERNS.match(q)),
        "is_acknowledgment": bool(ACKNOWLEDGMENT_PATTERNS.match(q)),
        "is_farewell": bool(FAREWELL_PATTERNS.match(q)),
        "is_offtopic": False,
        "has_domain_relevance": False,
        "needs_retrieval": True,
        "detected_language": detect_language(q),
    }

    if result["is_greeting"] or result["is_thanks"] or result["is_acknowledgment"] or result["is_farewell"]:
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
