"""Unit tests for safety pipeline."""

import pytest

from app.safety.query_classifier import classify_query
from app.safety.grounding_firewall import check_grounding, extract_citations
from app.safety.security_filter import contains_sensitive_info
from app.safety.response_integrity import validate_response_integrity


class TestQueryClassifier:
    """Tests for query classification."""

    def test_greeting_detection(self):
        """Should classify greetings correctly."""
        result = classify_query("Hello there!")
        assert result["category"] == "greeting"
        assert result["confidence"] > 0.8

    def test_off_topic_detection(self):
        """Should detect off-topic queries."""
        result = classify_query(
            "What's the weather like today?",
            domain_keywords=["health", "insurance", "hospital"],
        )
        assert result["category"] == "off-topic"

    def test_domain_query(self):
        """Should recognize domain-relevant queries."""
        result = classify_query(
            "How do I register for health insurance?",
            domain_keywords=["health", "insurance", "register"],
        )
        assert result["category"] == "domain"


class TestGroundingFirewall:
    """Tests for grounding enforcement."""

    def test_grounded_response(self):
        """Should pass for well-grounded responses."""
        context = ["Health insurance registration is available online."]
        response = "You can register for health insurance online through our portal."
        grounded, score = check_grounding(response, context)
        assert grounded is True
        assert score > 0.5

    def test_ungrounded_response(self):
        """Should flag ungrounded responses."""
        context = ["Health insurance registration is available online."]
        response = "You should eat apples every day for good health."
        grounded, score = check_grounding(response, context)
        assert grounded is False
        assert score < 0.3

    def test_citation_extraction(self):
        """Should extract citations from response."""
        response = "According to the policy [doc1], you can apply online."
        citations = extract_citations(response)
        assert "doc1" in citations


class TestSecurityFilter:
    """Tests for security filtering."""

    def test_pii_detection(self):
        """Should detect potential PII."""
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
        """Should pass safe responses."""
        has_sensitive, _ = contains_sensitive_info(
            "Please visit our website for more information."
        )
        assert has_sensitive is False


class TestResponseIntegrity:
    """Tests for response integrity validation."""

    def test_truncated_response(self):
        """Should detect truncated responses."""
        valid, reason = validate_response_integrity(
            "This response ends abruptly..."
        )
        assert valid is False
        assert "truncated" in reason.lower()

    def test_valid_response(self):
        """Should pass valid responses."""
        valid, _ = validate_response_integrity(
            "This is a complete sentence with proper ending."
        )
        assert valid is True
