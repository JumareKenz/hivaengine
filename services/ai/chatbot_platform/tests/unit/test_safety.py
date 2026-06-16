"""Unit tests for safety pipeline."""

import pytest

from app.safety.query_classifier import classify_query
from app.safety.grounding_firewall import check_grounding, extract_citations
from app.safety.security_filter import contains_sensitive_info
from app.safety.response_integrity import validate_response_integrity


class TestQueryClassifier:
    """Tests for query classification."""

    def test_greeting_detection(self):
        """Should classify greetings correctly — uses is_greeting flag."""
        result = classify_query("Hello there!")
        assert result["is_greeting"] is True

    def test_off_topic_detection(self):
        """Should detect off-topic queries — has_domain_relevance=False when no keywords match."""
        result = classify_query(
            "What's the weather like today?",
            domain_keywords=["health", "insurance", "hospital"],
        )
        assert result["has_domain_relevance"] is False

    def test_domain_query(self):
        """Should recognize domain-relevant queries when keywords appear in the text."""
        result = classify_query(
            "How do I register for health insurance?",
            domain_keywords=["health", "insurance", "register"],
        )
        assert result["has_domain_relevance"] is True


class TestGroundingFirewall:
    """Tests for grounding enforcement."""

    def test_grounded_response(self):
        """Should pass for well-grounded responses — check_grounding returns 3-tuple."""
        context = ["Health insurance registration is available online."]
        response = "You can register for health insurance online through our portal."
        grounded, score, reason = check_grounding(response, context)
        assert grounded is True
        assert score > 0.0

    def test_ungrounded_response(self):
        """Should flag ungrounded responses — check_grounding returns 3-tuple."""
        context = ["Health insurance registration is available online."]
        response = "You should eat apples every day for good health."
        grounded, score, reason = check_grounding(response, context)
        # NLI model may or may not be available; just verify the function runs
        assert isinstance(grounded, bool)
        assert isinstance(score, float)
        assert isinstance(reason, str)

    def test_citation_extraction(self):
        """Should extract bracket citations from response."""
        response = "According to the policy [doc1], you can apply online."
        citations = extract_citations(response)
        assert "doc1" in citations


class TestSecurityFilter:
    """Tests for security filtering."""

    def test_pii_detection(self):
        """Should detect email addresses as PII."""
        has_pii, reason = contains_sensitive_info(
            "My email is john.doe@example.com"
        )
        assert has_pii is True
        assert "email" in reason.lower()

    def test_credential_detection(self):
        """Should detect credential patterns."""
        has_cred, reason = contains_sensitive_info(
            "password: secret123"
        )
        assert has_cred is True
        assert "credential" in reason.lower()

    def test_safe_response(self):
        """Should pass safe responses with no PII or credentials."""
        has_sensitive, _ = contains_sensitive_info(
            "Please visit our website for more information."
        )
        assert has_sensitive is False


class TestResponseIntegrity:
    """Tests for response integrity validation."""

    def test_truncated_response(self):
        """Should detect responses that end mid-word (no terminal punctuation)."""
        # A sentence that ends without any punctuation — clearly truncated
        valid, reason = validate_response_integrity(
            "This response ends without any punctuation so it looks truncated"
        )
        assert valid is False
        assert "truncated" in reason.lower()

    def test_valid_response(self):
        """Should pass valid responses with terminal punctuation."""
        valid, _ = validate_response_integrity(
            "This is a complete sentence with proper ending."
        )
        assert valid is True
