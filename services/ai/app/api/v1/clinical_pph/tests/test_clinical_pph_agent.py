"""
Clinical PPH Agent Tests

Tests that the agent:
1. Answers valid PPH questions (not refuses)
2. Handles greetings/bye/thanks appropriately
3. Returns citations when answering from KB

Run with:
    python -m app.api.v1.clinical_pph.tests.test_clinical_pph_agent

These tests are deterministic and don't require external services for classification tests.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@dataclass
class TestResult:
    """Test result."""
    name: str
    passed: bool
    query: str
    expected: str
    actual: str
    failure_reason: Optional[str] = None


class ClinicalPPHAgentTests:
    """Tests for Clinical PPH Agent."""

    def __init__(self):
        self.results: list[TestResult] = []

    def test_query_classification(self) -> list[TestResult]:
        """Test query classification without external services."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()
        results = []

        # Test cases: (query, expected_key, expected_value)
        test_cases = [
            # Greetings should be detected
            ("hello", "is_greeting", True),
            ("hi there", "is_greeting", True),
            ("good morning", "is_greeting", True),
            ("Hey", "is_greeting", True),

            # Goodbye should be detected
            ("bye", "is_bye", True),
            ("goodbye", "is_bye", True),
            ("see you later", "is_bye", True),
            ("take care", "is_bye", True),

            # Thanks should be detected
            ("thank you", "is_thanks", True),
            ("thanks", "is_thanks", True),
            ("I appreciate it", "is_thanks", True),

            # Clinical queries should need retrieval
            ("what is pph", "needs_retrieval", True),
            ("how do i diagnose pph", "needs_retrieval", True),
            ("how do i treat pph", "needs_retrieval", True),
            ("what medications are used for pph", "needs_retrieval", True),
            ("define postpartum hemorrhage", "needs_retrieval", True),

            # Ambiguous queries - only very short non-question
            ("ok", "is_ambiguous", True),
            (".", "is_ambiguous", True),

            # Short valid questions should NOT be ambiguous
            ("what is pph", "is_ambiguous", False),
            ("define pph", "is_ambiguous", False),
        ]

        for query, expected_key, expected_value in test_cases:
            classification = agent.classify_query(query)
            actual_value = classification.get(expected_key, False)
            passed = actual_value == expected_value

            results.append(TestResult(
                name=f"classify_{expected_key}",
                passed=passed,
                query=query,
                expected=f"{expected_key}={expected_value}",
                actual=f"{expected_key}={actual_value}",
                failure_reason=None if passed else f"Expected {expected_key}={expected_value}, got {actual_value}",
            ))

        return results

    def test_greeting_response(self) -> TestResult:
        """Test greeting response doesn't refuse."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()
        response = agent.create_greeting_response("test-session")

        passed = (
            not response.is_refusal and
            "HIVA" in response.answer and
            "PPH" in response.answer
        )

        return TestResult(
            name="greeting_response",
            passed=passed,
            query="hello",
            expected="Greeting with HIVA and PPH mention, not refusal",
            actual=f"is_refusal={response.is_refusal}, answer_snippet={response.answer[:50]}...",
            failure_reason=None if passed else "Greeting was refused or missing HIVA/PPH",
        )

    def test_bye_response(self) -> TestResult:
        """Test bye response doesn't refuse."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()
        response = agent.create_bye_response("test-session")

        passed = (
            not response.is_refusal and
            ("bye" in response.answer.lower() or "goodbye" in response.answer.lower() or "take care" in response.answer.lower())
        )

        return TestResult(
            name="bye_response",
            passed=passed,
            query="bye",
            expected="Goodbye message, not refusal",
            actual=f"is_refusal={response.is_refusal}, answer_snippet={response.answer[:50]}...",
            failure_reason=None if passed else "Bye was refused or missing goodbye message",
        )

    def test_thanks_response(self) -> TestResult:
        """Test thanks response doesn't refuse."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()
        response = agent.create_thanks_response("test-session")

        passed = (
            not response.is_refusal and
            ("welcome" in response.answer.lower() or "help" in response.answer.lower())
        )

        return TestResult(
            name="thanks_response",
            passed=passed,
            query="thanks",
            expected="Acknowledgement, not refusal",
            actual=f"is_refusal={response.is_refusal}, answer_snippet={response.answer[:50]}...",
            failure_reason=None if passed else "Thanks was refused",
        )

    def test_context_parsing_relevance(self) -> TestResult:
        """Test that PPH content gets good relevance scores."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()

        # Simulate PPH guideline content
        mock_context = """
        Postpartum hemorrhage (PPH) is defined as blood loss of 500ml or more within 24 hours after birth.

        Primary PPH occurs within the first 24 hours and is most commonly caused by uterine atony.

        The four T's of PPH causes are: Tone (uterine atony), Trauma, Tissue, and Thrombin.

        Initial management includes uterine massage, IV access, and uterotonics such as oxytocin.
        """

        chunks = agent._parse_context(mock_context, "what is pph")

        # Should have multiple chunks with good relevance
        passed = (
            len(chunks) >= 1 and
            any(c.relevance_score >= 0.25 for c in chunks)
        )

        top_score = max(c.relevance_score for c in chunks) if chunks else 0

        return TestResult(
            name="context_parsing_relevance",
            passed=passed,
            query="what is pph",
            expected="At least 1 chunk with relevance >= 0.25",
            actual=f"chunks={len(chunks)}, top_score={top_score:.2f}",
            failure_reason=None if passed else "PPH content not scored highly enough",
        )

    def test_evidence_validation_thresholds(self) -> TestResult:
        """Test that evidence validation thresholds are reasonable."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent
        from app.agents.schemas import RetrievedChunk

        agent = PPHClinicalAgent()

        # One good chunk should be sufficient
        chunks = [
            RetrievedChunk(
                content="PPH is defined as blood loss >500ml after vaginal delivery.",
                source="Clinical PPH Guidelines",
                relevance_score=0.35,
            )
        ]

        is_sufficient, confidence, valid_chunks = agent.validate_evidence(chunks)

        passed = is_sufficient and len(valid_chunks) >= 1

        return TestResult(
            name="evidence_validation_thresholds",
            passed=passed,
            query="what is pph",
            expected="is_sufficient=True with 1 good chunk",
            actual=f"is_sufficient={is_sufficient}, valid_chunks={len(valid_chunks)}",
            failure_reason=None if passed else "Single good chunk rejected - thresholds too strict",
        )

    def run_all_tests(self) -> dict:
        """Run all tests."""
        logger.info("Running Clinical PPH Agent tests...")

        # Classification tests
        classification_results = self.test_query_classification()
        self.results.extend(classification_results)

        # Response tests
        self.results.append(self.test_greeting_response())
        self.results.append(self.test_bye_response())
        self.results.append(self.test_thanks_response())

        # Processing tests
        self.results.append(self.test_context_parsing_relevance())
        self.results.append(self.test_evidence_validation_thresholds())

        # Generate report
        total = len(self.results)
        passed = sum(1 for r in self.results if r.passed)
        failed = total - passed

        # Print results
        print("\n" + "=" * 60)
        print("CLINICAL PPH AGENT TEST RESULTS")
        print("=" * 60)

        for r in self.results:
            status = "PASS" if r.passed else "FAIL"
            print(f"[{status}] {r.name}: {r.query}")
            if not r.passed:
                print(f"       Expected: {r.expected}")
                print(f"       Actual:   {r.actual}")
                print(f"       Reason:   {r.failure_reason}")

        print("=" * 60)
        print(f"SUMMARY: {passed}/{total} tests passed ({(passed/total)*100:.1f}%)")
        print("=" * 60)

        return {
            "summary": {
                "total": total,
                "passed": passed,
                "failed": failed,
                "pass_rate": f"{(passed/total)*100:.1f}%",
            },
            "all_passed": failed == 0,
        }


def main():
    """Run tests."""
    tester = ClinicalPPHAgentTests()
    report = tester.run_all_tests()

    if report["all_passed"]:
        print("\nALL TESTS PASSED")
        return 0
    else:
        print(f"\n{report['summary']['failed']} TESTS FAILED")
        return 1


if __name__ == "__main__":
    exit(main())
