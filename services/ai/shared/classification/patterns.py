"""
Compiled regex pattern sets for query classification.

Every pattern here is copied verbatim from its source of truth rather than
rewritten, so behavior is provably unchanged:
  - Greeting/thanks/acknowledgment/farewell patterns (incl. Hausa) and
    detect_language() are from
    chatbot_platform/app/safety/query_classifier.py — the only one of the
    two existing classifiers with language detection.
  - Ambiguous-query patterns are from app/providers_rag/safety.py's
    QueryClassifier._ambiguous_patterns — chatbot_platform's classifier
    never had this category.
  - Each service's off-topic list is kept as its own named constant
    (CHATBOT_PLATFORM_OFFTOPIC_PATTERNS / PROVIDERS_RAG_OFFTOPIC_PATTERNS)
    rather than merged into one list — they encode different product
    policies (generic small talk vs. provider-portal-specific exclusions
    like HR/salary and medical-diagnosis redirects) and merging them would
    change what counts as off-topic for each bot.

See shared/classification/classifier.py for how these are applied, and
/root/.claude/plans/splendid-conjuring-dream.md ("Milestone 3") for why this
package exists as named, per-service pattern sets instead of one merged list.
"""

from __future__ import annotations

import re

# ── Social patterns (chatbot_platform/app/safety/query_classifier.py) ──────────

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


# ── chatbot_platform's greeting/thanks/etc. are also its off-topic list ────────

CHATBOT_PLATFORM_OFFTOPIC_PATTERNS = [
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

# ── providers_rag social + off-topic + ambiguous patterns ──────────────────────
# (app/providers_rag/safety.py QueryClassifier)

PROVIDERS_RAG_GREETING_PATTERNS = [
    re.compile(r"^(hi|hello|hey|yo|greetings|good\s+(morning|afternoon|evening))[!.,\s]*$", re.IGNORECASE),
]

PROVIDERS_RAG_THANKS_PATTERNS = [
    re.compile(r"\b(thank|thanks|thank\s+you|appreciate|grateful)\b", re.IGNORECASE),
]

PROVIDERS_RAG_OFFTOPIC_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        # General knowledge
        r"\b(weather|sports|news|politics|movie|music|game|recipe)\b",
        r"\b(who is|what is the capital|how tall|how old)\b",
        r"\b(joke|funny|laugh|entertain)\b",
        # Tech unrelated to portal
        r"\b(ai[- ]?powered|machine learning|blockchain|crypto)\b",
        r"\b(aws|azure|google cloud|kubernetes)\b",
        # HR/salary topics (not portal domain)
        r"\b(salary|wage|compensation|pay scale|bonus|promotion)\b",
        # Medical advice (redirect to clinical resources)
        r"\b(diagnose|diagnosis|treatment plan|prescription|dosage)\b",
        r"\b(symptoms|side effects|drug interaction)\b",
        # Customer/beneficiary topics (different domain)
        r"\b(my coverage|my benefits|am i eligible|can i enroll)\b",
        # General chat
        r"\b(tell me about yourself|who are you|your name)\b",
        r"\b(what can you do|help me with|capabilities)\b",
    ]
]

PROVIDERS_RAG_AMBIGUOUS_PATTERNS = [
    re.compile(r"^(it|this|that|they|them|those|these)[\s\?]*$", re.IGNORECASE),
    re.compile(r"^(what|how|why|when|where)[\s\?]*$", re.IGNORECASE),
]

PROVIDERS_RAG_DOMAIN_QUESTION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"how (do|can|to) i",
        r"what (should|do|can) i",
        r"why (is|does|can't|won't)",
        r"where (can|do|is)",
        r"(i can't|i cannot|unable to)",
        r"(not working|not showing|not loading)",
        r"(error|issue|problem|trouble)",
    ]
]

PROVIDERS_RAG_DOMAIN_KEYWORDS = frozenset({
    # Portal operations
    "portal", "login", "password", "reset", "access", "account",
    # Claims processing
    "claim", "claims", "submit", "submission", "authorization", "auth", "code",
    # Provider operations
    "provider", "facility", "healthcare", "hospital", "clinic",
    # Enrollee management (provider side)
    "enrollee", "enrolment", "enrollment", "lookup", "search", "find",
    "dependant", "dependent", "principal",
    # Services and benefits (provider side)
    "benefit", "service", "drug", "drugs", "tariff",
    # Technical support
    "ict", "system", "error", "issue", "problem", "not working",
    "browser", "chrome", "firefox", "loading",
    # Specific features
    "referral", "encounter", "emr", "m&e", "offline", "online", "batch",
    # Organizations
    "ohis", "kgshia", "claimify", "sector",
})

PROVIDERS_RAG_REDIRECT_KEYWORDS = frozenset({
    "my coverage", "my policy", "my card", "my enrollment",
    "am i covered", "am i eligible", "how do i enroll",
    "where can i go", "which hospital", "nearest facility",
})
