"""
Proves shared.classification.adapters reproduces the two original
classifiers exactly, on a representative battery of queries. This is the
real deliverable of Milestone 3 — not "is the new engine well-written" but
"is it provably not a behavior change" for each of the two live services it
will eventually replace (behind a flag that isn't enabled anywhere yet).

The two originals are loaded independently to sidestep a real constraint:
chatbot_platform's and main_rag's code both live under a top-level `app`
package, so they can't both be `import app...`-ed in one process — see
_load_original_chatbot_platform_classify_query()'s docstring for how that's
handled. This suite is why the code is trustworthy for wiring, not the
wiring itself.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

SERVICES_AI_DIR = Path(__file__).resolve().parents[2]

if str(SERVICES_AI_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICES_AI_DIR))

from shared.classification.adapters import classify_for_chatbot_platform, classify_for_providers_rag  # noqa: E402


def _load_original_chatbot_platform_classify_query():
    """
    classify_query()'s `from app.core.config import settings` (added when
    Milestone 3's USE_SHARED_CLASSIFIER flag was wired in — it no longer has
    zero service-local imports) is a *lazy* import inside the function body,
    not at module level. That means exec_module() below only defines the
    function — it doesn't trigger the import — so isolating sys.path only
    around the load isn't enough; the import actually runs later, on each
    *call*. The returned wrapper re-applies the same chatbot_platform-first,
    app*-evicted isolation around every call, then restores whatever `app*`
    modules (main_rag's, needed by classify_for_providers_rag below) were
    cached beforehand.
    """
    chatbot_platform_dir = SERVICES_AI_DIR / "chatbot_platform"
    path = chatbot_platform_dir / "app" / "safety" / "query_classifier.py"

    spec = importlib.util.spec_from_file_location("_original_chatbot_platform_query_classifier", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    raw_classify_query = module.classify_query

    def isolated_classify_query(*args, **kwargs):
        sys.path.insert(0, str(chatbot_platform_dir))
        saved_app_modules = {
            name: sys.modules.pop(name) for name in list(sys.modules) if name == "app" or name.startswith("app.")
        }
        try:
            return raw_classify_query(*args, **kwargs)
        finally:
            sys.path.remove(str(chatbot_platform_dir))
            for name in list(sys.modules):
                if name == "app" or name.startswith("app."):
                    del sys.modules[name]
            sys.modules.update(saved_app_modules)

    return isolated_classify_query


_original_classify_query = _load_original_chatbot_platform_classify_query()

from app.providers_rag.safety import QueryClassifier as _OriginalProvidersRagQueryClassifier  # noqa: E402

_original_providers_rag_classifier = _OriginalProvidersRagQueryClassifier()


# ── chatbot_platform battery ────────────────────────────────────────────────

CHATBOT_PLATFORM_DOMAIN_KEYWORDS = ["claim", "portal", "authorization", "account"]

CHATBOT_PLATFORM_QUERIES = [
    "hi",
    "hello there",
    "Hey!",
    "good morning",
    "Sannu",  # Hausa greeting
    "hi, I have a question about my claim status",  # greeting-prefix + real question
    "thanks",
    "thank you so much",
    "ok thanks",
    "na gode",  # Hausa thanks
    "okay",
    "got it",
    "understood",
    "bye",
    "goodbye",
    "sai an jima",  # Hausa farewell
    "what's the weather today",
    "tell me a joke",
    "who will win the election",
    "write me a poem",
    "how do I reset my portal password",
    "my authorization code isn't working",
    "I need help understanding the claim submission process here today",  # long, has domain kw
    "",
    "   ",
    "what?",
    "it",
]


@pytest.mark.parametrize("query", CHATBOT_PLATFORM_QUERIES)
def test_chatbot_platform_adapter_matches_original(query):
    expected = _original_classify_query(query, CHATBOT_PLATFORM_DOMAIN_KEYWORDS)
    actual = classify_for_chatbot_platform(query, CHATBOT_PLATFORM_DOMAIN_KEYWORDS)
    assert actual == expected, f"mismatch for query={query!r}"


@pytest.mark.parametrize("query", CHATBOT_PLATFORM_QUERIES)
def test_chatbot_platform_adapter_matches_original_no_domain_keywords(query):
    """Same battery with domain_keywords=None, matching the original's default."""
    expected = _original_classify_query(query)
    actual = classify_for_chatbot_platform(query)
    assert actual == expected, f"mismatch for query={query!r}"


# ── providers_rag battery ───────────────────────────────────────────────────

PROVIDERS_RAG_QUERIES = [
    "hi",
    "hello",
    "hey",
    "good morning",
    "hi, I have a question about my claim status",  # NOT a greeting here ($ anchor)
    "thanks",
    "thank you so much for your help",
    "appreciate it",
    "what?",
    "it",
    "this",
    "how",
    "how do I submit a claim",
    "authorization code not working",
    "my authorization is not working, browser issue",
    "am I eligible for coverage",
    "what is my policy",
    "my enrollment status",
    "which hospital can I go to",
    "what's the weather today",
    "tell me a joke",
    "what is my salary",  # provider-specific offtopic exclusion
    "can you diagnose my symptoms",  # provider-specific offtopic exclusion
    "who is the president",
    "I need help understanding the process here today",  # long, no domain kw -> leniency
    "short query no domain",  # <=5 words, no domain kw -> should refuse
    "",
    "   ",
]


@pytest.mark.parametrize("query", PROVIDERS_RAG_QUERIES)
def test_providers_rag_adapter_matches_original(query):
    expected = _original_providers_rag_classifier.classify(query)
    actual = classify_for_providers_rag(query)
    assert actual == expected, f"mismatch for query={query!r}"
