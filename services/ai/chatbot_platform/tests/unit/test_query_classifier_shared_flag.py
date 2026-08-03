"""
Tests for the USE_SHARED_CLASSIFIER flag added to
app/safety/query_classifier.py's classify_query().

Flag off (the default) must behave exactly as before — the private regex
implementation runs, and shared.classification is never imported. Flag on
must delegate to shared.classification.adapters.classify_for_chatbot_platform
and return the same result (already proven equivalent in
shared/tests/test_classification_equivalence.py; this test just proves the
flag actually switches between the two).
"""

from unittest.mock import patch

from app.safety.query_classifier import classify_query


def test_flag_off_never_imports_shared_classification(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_CLASSIFIER", False)

    with patch("shared.classification.adapters.classify_for_chatbot_platform") as mock_shared:
        result = classify_query("hello there")

    mock_shared.assert_not_called()
    assert result["is_greeting"] is True


def test_flag_on_delegates_to_shared_classification(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "USE_SHARED_CLASSIFIER", True)

    with patch(
        "shared.classification.adapters.classify_for_chatbot_platform",
        return_value={"sentinel": "from-shared"},
    ) as mock_shared:
        result = classify_query("hello there", ["claim"])

    mock_shared.assert_called_once_with("hello there", ["claim"])
    assert result == {"sentinel": "from-shared"}
