"""
Tests for the use_shared_classifier flag added to
app/providers_rag/config.py's ProviderRAGConfig, consumed by
QueryClassifier.classify() in app/providers_rag/safety.py.

Flag off (the default) must behave exactly as before — the private regex
implementation runs, and shared.classification is never imported. Flag on
must delegate to shared.classification.adapters.classify_for_providers_rag
(already proven equivalent in
shared/tests/test_classification_equivalence.py; this test just proves the
flag actually switches between the two).
"""

import dataclasses
from unittest.mock import patch

from app.providers_rag.config import provider_rag_config
from app.providers_rag.safety import QueryClassifier

# provider_rag_config is a frozen dataclass singleton, so tests rebind the
# module-level name that app.providers_rag.safety.classify() actually reads
# (via dataclasses.replace) rather than mutating the frozen instance.


def test_flag_off_never_imports_shared_classification(monkeypatch):
    monkeypatch.setattr(
        "app.providers_rag.safety.provider_rag_config",
        dataclasses.replace(provider_rag_config, use_shared_classifier=False),
    )
    classifier = QueryClassifier()

    with patch("shared.classification.adapters.classify_for_providers_rag") as mock_shared:
        result = classifier.classify("hi")

    mock_shared.assert_not_called()
    assert result["is_greeting"] is True


def test_flag_on_delegates_to_shared_classification(monkeypatch):
    monkeypatch.setattr(
        "app.providers_rag.safety.provider_rag_config",
        dataclasses.replace(provider_rag_config, use_shared_classifier=True),
    )
    classifier = QueryClassifier()

    with patch(
        "shared.classification.adapters.classify_for_providers_rag",
        return_value={"sentinel": "from-shared"},
    ) as mock_shared:
        result = classifier.classify("hi")

    mock_shared.assert_called_once_with("hi")
    assert result == {"sentinel": "from-shared"}
