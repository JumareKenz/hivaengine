"""
Conversational intent detection for non-analytical queries.
Handles greetings, farewells, thanks, help requests, and other social inputs
so the SQL pipeline doesn't waste a Groq call on "hello".
"""
import re
from typing import Optional, Dict

# ---------------------------------------------------------------------------
# Analytical keyword guard
# If any of these appear in the text, the input is a data query, not social.
# ---------------------------------------------------------------------------
_ANALYTICAL_RE = re.compile(
    r"\b("
    r"how\s*many|show\s*me|list\s*(all|the|top)?|count\s*(all|of)?|"
    r"what\s*(is|are)\s*the\s*(top|most|average|total|number|highest|lowest)|"
    r"compare|versus|\bvs\b|"
    r"diagnos|claims|enrollees|providers|hospitals|facilities|"
    r"treatment|percentage|breakdown|trend|monthly|weekly|annual|"
    r"rank|ranking|budget|spending|revenue|discharge|mortality|"
    r"average|total\s+\w+|minimum|maximum|highest|lowest|"
    r"how\s+does\s+\w+\s+(rank|perform|compare)"
    r")\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Strict full-match patterns — fastest path for simple single-phrase inputs
# ---------------------------------------------------------------------------
_STRICT_PATTERNS = {
    "greeting": re.compile(
        r"^\s*(hi+|hello+|hey+|good\s*(morning|afternoon|evening|day)|"
        r"howdy|yo+|sup|what'?s?\s*up|greetings|salam|assalam)"
        r"[\s!.?]*$",
        re.IGNORECASE,
    ),
    "farewell": re.compile(
        r"^\s*(bye+|goodbye|good\s*night|see\s*you|later|take\s*care|"
        r"ciao|cheers|peace)"
        r"[\s!.?]*$",
        re.IGNORECASE,
    ),
    "thanks": re.compile(
        r"^\s*(thanks?|thank\s*you|thx|ty|appreciate\s*it|much\s*appreciated|"
        r"thanks?\s*a?\s*lot|grateful)"
        r"[\s!.?]*$",
        re.IGNORECASE,
    ),
    "help": re.compile(
        r"^\s*(help|what\s*can\s*you\s*do|how\s*do\s*i|"
        r"what\s*are\s*you|who\s*are\s*you|what\s*is\s*this)"
        r"[\s!.?]*$",
        re.IGNORECASE,
    ),
    "affirmative": re.compile(
        r"^\s*(ok+|okay|sure|yes|yep|yup|alright|got\s*it|cool|nice|great)"
        r"[\s!.?]*$",
        re.IGNORECASE,
    ),
}

# ---------------------------------------------------------------------------
# Starts-with patterns — for richer conversational inputs ("Hello! I'm the
# director of Osun HIA...") matched only when no analytical keywords present.
# ---------------------------------------------------------------------------
_GREETING_START = re.compile(
    r"^\s*(hi+|hello+|hey+|good\s*(morning|afternoon|evening|day)|"
    r"howdy|greetings|salam|assalam)\b",
    re.IGNORECASE,
)
_FAREWELL_START = re.compile(
    r"^\s*(bye+|goodbye+|good\s*night|see\s*you|later|take\s*care|"
    r"ciao|cheers|farewell|it\s*was\s*(nice|great|a\s*pleasure)|"
    r"until\s*next\s*time|have\s*a\s*(great|good|nice|wonderful)\s*(day|evening|night|time))\b",
    re.IGNORECASE,
)
_THANKS_START = re.compile(
    r"^\s*(thank\s*you|thanks|appreciate|grateful)\b",
    re.IGNORECASE,
)
# Extended help patterns: "What can you help me with?", "How can you assist?"
_HELP_EXTENDED = re.compile(
    r"^\s*("
    r"what\s*can\s*you\s*(help|assist|do\s*for)|"
    r"how\s*can\s*you\s*(help|assist)|"
    r"what\s*do\s*you\s*(do|help\s*with)|"
    r"help\s*me\s*(understand|know)|"
    r"what\s*kind\s*of\s*(help|assistance|questions)|"
    r"what\s*types?\s*of\s*(questions|queries|data)|"
    r"what\s*information\s*(can|do)\s*you"
    r")\b",
    re.IGNORECASE,
)
# Executive briefing / situation report requests (prose → canned guidance)
_BRIEFING_RE = re.compile(
    r"\b("
    r"briefing|brief\s+(?:me|the|for)|prepare\s+(a\s+)?(report|brief)|"
    r"executive\s+(summary|report|brief)|"
    r"summarize\s+(for|to\s+the|the\s+key)|"
    r"situation\s+report|talking\s+points|"
    r"prepare\s+(for|to\s+present|for\s+the)\s+\w"
    r")\b",
    re.IGNORECASE,
)


_RESPONSES: Dict[str, Dict] = {
    "greeting": {
        "summary": (
            "Hello! I'm the HIVA Admin Analytics Assistant. "
            "I can help you explore health insurance data for your state.\n\n"
            "Here are some things you can ask me:\n"
            "- \"How many enrollees are registered?\"\n"
            "- \"Show me the top 10 hospitals by claims\"\n"
            "- \"What is the monthly enrollment trend?\"\n"
            "- \"How many claims were submitted this week?\"\n"
            "- \"What is the average claim amount?\"\n\n"
            "Just type a question about your state's data and I'll query the database for you."
        ),
    },
    "farewell": {
        "summary": (
            "Goodbye! Feel free to come back anytime you need analytics insights. "
            "Have a great day!"
        ),
    },
    "thanks": {
        "summary": (
            "You're welcome! If you have more questions about the data, "
            "just ask. I'm here to help."
        ),
    },
    "help": {
        "summary": (
            "I'm the HIVA Admin Analytics Assistant. I translate your questions "
            "into database queries and return real data.\n\n"
            "Try asking things like:\n"
            "- \"How many enrollees are in this state?\"\n"
            "- \"Show claims submitted in the last 30 days\"\n"
            "- \"Which hospitals have the most enrollees?\"\n"
            "- \"What is the gender breakdown of enrollees?\"\n"
            "- \"Compare monthly claims for the past 6 months\"\n\n"
            "I work with enrollment, claims, hospitals, and provider data."
        ),
    },
    "affirmative": {
        "summary": (
            "Great! What would you like to know? "
            "You can ask me about enrollees, claims, hospitals, or any health insurance data."
        ),
    },
    "executive_briefing": {
        "summary": (
            "I can help you build a data-driven briefing. "
            "Here are the key metrics I can pull for you:\n\n"
            "- Total active enrollees and monthly trend\n"
            "- Claims submitted and approval rates this quarter\n"
            "- Top 5 hospitals by claims volume\n"
            "- Top 10 conditions (diseases) by frequency\n"
            "- Gender and age breakdown of enrollees\n"
            "- Average claim processing time\n\n"
            "Try asking each metric individually, for example:\n"
            "\"How many enrollees are registered this month?\" or\n"
            "\"What are the top 10 diseases by claims this quarter?\""
        ),
    },
}


def detect_conversational(query: str) -> Optional[str]:
    """
    Check if the query is conversational (not analytical).
    Returns the intent key ('greeting', 'farewell', etc.) or None.

    Two-pass detection:
    1. Strict full-match patterns for simple single-phrase inputs.
    2. Starts-with patterns for richer inputs (e.g., "Hello! I'm the HIA director..."),
       skipped if analytical data keywords are present.
    """
    text = query.strip()

    # Hard limit: very long texts are always analytical
    if len(text) > 200:
        return None

    # Pass 1: strict full-match (fastest path)
    for intent, pattern in _STRICT_PATTERNS.items():
        if pattern.match(text):
            return intent

    # Pass 2: starts-with patterns — only when no analytical keywords present
    # (Prevents "Hello! What are the top 10 diseases?" from being classified as greeting)
    if _ANALYTICAL_RE.search(text):
        return None

    if _GREETING_START.match(text):
        return "greeting"
    if _FAREWELL_START.match(text):
        return "farewell"
    if _THANKS_START.match(text) and len(text) <= 80:
        return "thanks"
    if _HELP_EXTENDED.match(text):
        return "help"
    if _BRIEFING_RE.search(text):
        return "executive_briefing"

    return None


def get_conversational_response(intent: str, state_name: str) -> Dict:
    """
    Build a StateQueryResponse-compatible dict for a conversational intent.
    """
    resp = _RESPONSES.get(intent, _RESPONSES["greeting"])
    return {
        "success": True,
        "summary": resp["summary"],
        "source": "conversational",
        "confidence": 1.0,
    }
