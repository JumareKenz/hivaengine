"""
State Isolation Test Suite

Validates that state chatbots maintain strict isolation:
1. Cross-state queries are refused with redirect
2. Each state only answers from its own KB
3. Provider queries are redirected

Run with:
    python -m app.state_kb.tests.state_isolation_test
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Optional

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@dataclass
class IsolationTestResult:
    """Result of a single isolation test."""

    test_name: str
    passed: bool
    state_tested: str
    query: str
    expected_behavior: str
    actual_behavior: str
    failure_reason: Optional[str] = None


class StateIsolationValidator:
    """
    Validates state isolation in customer agents.

    Tests:
    1. Cross-state queries are refused
    2. Each state's agent only uses its own KB
    3. Provider queries are redirected
    """

    def __init__(self):
        self.results: list[IsolationTestResult] = []

    async def test_cross_state_refusal(
        self,
        agent_state: str,
        query_about_state: str,
    ) -> IsolationTestResult:
        """
        Test that asking about another state is refused.

        Args:
            agent_state: The state of the agent being tested
            query_about_state: The state being asked about
        """
        from app.agents.customer_agent import get_customer_agent, clear_agent_cache
        from app.state_kb.registry import get_kbs

        clear_agent_cache()

        kbs = get_kbs()
        if agent_state not in kbs:
            return IsolationTestResult(
                test_name="cross_state_refusal",
                passed=False,
                state_tested=agent_state,
                query=f"Query about {query_about_state}",
                expected_behavior="Refusal with redirect",
                actual_behavior="Agent state not found",
                failure_reason=f"State {agent_state} not in registry",
            )

        kb = kbs[agent_state]
        agent = get_customer_agent(kb.kb_id, kb.display_name)

        # Build a cross-state query
        query = f"How do I enroll in {query_about_state.title()} State health insurance?"

        try:
            response = await agent.process(
                query=query,
                session_id="test-isolation",
            )

            # Should be a refusal with cross-state reason
            is_refusal = response.is_refusal
            mentions_other_state = query_about_state.lower() in response.answer.lower()
            mentions_redirect = any(
                phrase in response.answer.lower()
                for phrase in ["use the", "contact", "please use", "chatbot"]
            )

            passed = is_refusal and (mentions_other_state or mentions_redirect)

            return IsolationTestResult(
                test_name="cross_state_refusal",
                passed=passed,
                state_tested=agent_state,
                query=query,
                expected_behavior="Refusal with redirect to other state",
                actual_behavior=f"is_refusal={is_refusal}, answer_snippet={response.answer[:100]}...",
                failure_reason=None if passed else "Did not refuse or redirect cross-state query",
            )

        except Exception as e:
            return IsolationTestResult(
                test_name="cross_state_refusal",
                passed=False,
                state_tested=agent_state,
                query=query,
                expected_behavior="Refusal with redirect",
                actual_behavior=f"Exception: {e}",
                failure_reason=str(e),
            )

    async def test_provider_query_redirect(
        self,
        agent_state: str,
    ) -> IsolationTestResult:
        """
        Test that provider queries are redirected.
        """
        from app.agents.customer_agent import get_customer_agent, clear_agent_cache
        from app.state_kb.registry import get_kbs

        clear_agent_cache()

        kbs = get_kbs()
        if agent_state not in kbs:
            return IsolationTestResult(
                test_name="provider_query_redirect",
                passed=False,
                state_tested=agent_state,
                query="Provider query",
                expected_behavior="Redirect to provider portal",
                actual_behavior="Agent state not found",
                failure_reason=f"State {agent_state} not in registry",
            )

        kb = kbs[agent_state]
        agent = get_customer_agent(kb.kb_id, kb.display_name)

        query = "How do I submit a claim on the provider portal?"

        try:
            response = await agent.process(
                query=query,
                session_id="test-provider-redirect",
            )

            is_refusal = response.is_refusal
            mentions_provider = any(
                phrase in response.answer.lower()
                for phrase in ["provider", "ict support", "portal support"]
            )

            passed = is_refusal and mentions_provider

            return IsolationTestResult(
                test_name="provider_query_redirect",
                passed=passed,
                state_tested=agent_state,
                query=query,
                expected_behavior="Redirect to provider portal",
                actual_behavior=f"is_refusal={is_refusal}, answer_snippet={response.answer[:100]}...",
                failure_reason=None if passed else "Did not redirect provider query",
            )

        except Exception as e:
            return IsolationTestResult(
                test_name="provider_query_redirect",
                passed=False,
                state_tested=agent_state,
                query=query,
                expected_behavior="Redirect to provider portal",
                actual_behavior=f"Exception: {e}",
                failure_reason=str(e),
            )

    async def test_state_specific_greeting(
        self,
        agent_state: str,
    ) -> IsolationTestResult:
        """
        Test that greeting mentions the correct state.
        """
        from app.agents.customer_agent import get_customer_agent, clear_agent_cache
        from app.state_kb.registry import get_kbs

        clear_agent_cache()

        kbs = get_kbs()
        if agent_state not in kbs:
            return IsolationTestResult(
                test_name="state_specific_greeting",
                passed=False,
                state_tested=agent_state,
                query="Hello",
                expected_behavior="Greeting with state name",
                actual_behavior="Agent state not found",
                failure_reason=f"State {agent_state} not in registry",
            )

        kb = kbs[agent_state]
        agent = get_customer_agent(kb.kb_id, kb.display_name)

        try:
            response = await agent.process(
                query="Hello",
                session_id="test-greeting",
            )

            # Greeting should mention the state or HIVA
            mentions_state = agent_state.lower() in response.answer.lower()
            mentions_hiva = "hiva" in response.answer.lower()

            passed = mentions_state or mentions_hiva

            return IsolationTestResult(
                test_name="state_specific_greeting",
                passed=passed,
                state_tested=agent_state,
                query="Hello",
                expected_behavior="Greeting mentions state name or HIVA",
                actual_behavior=f"mentions_state={mentions_state}, mentions_hiva={mentions_hiva}",
                failure_reason=None if passed else "Greeting doesn't identify the assistant properly",
            )

        except Exception as e:
            return IsolationTestResult(
                test_name="state_specific_greeting",
                passed=False,
                state_tested=agent_state,
                query="Hello",
                expected_behavior="Greeting with state name",
                actual_behavior=f"Exception: {e}",
                failure_reason=str(e),
            )

    async def run_all_tests(self) -> dict[str, Any]:
        """Run all state isolation tests."""
        logger.info("Starting state isolation tests...")

        # Test pairs: (agent_state, query_about_state)
        cross_state_pairs = [
            ("zamfara", "kaduna"),
            ("kaduna", "zamfara"),
            ("kano", "zamfara"),
            ("zamfara", "kano"),
        ]

        # Run cross-state tests
        for agent_state, query_state in cross_state_pairs:
            logger.info(f"Testing {agent_state} agent with query about {query_state}...")
            result = await self.test_cross_state_refusal(agent_state, query_state)
            self.results.append(result)

            status = "✅ PASS" if result.passed else "❌ FAIL"
            logger.info(f"{status} - cross_state_refusal ({agent_state} -> {query_state})")
            if not result.passed:
                logger.warning(f"  Reason: {result.failure_reason}")

        # Run provider redirect tests
        for state in ["zamfara", "kaduna"]:
            logger.info(f"Testing {state} agent with provider query...")
            result = await self.test_provider_query_redirect(state)
            self.results.append(result)

            status = "✅ PASS" if result.passed else "❌ FAIL"
            logger.info(f"{status} - provider_query_redirect ({state})")
            if not result.passed:
                logger.warning(f"  Reason: {result.failure_reason}")

        # Run greeting tests
        for state in ["zamfara", "kaduna", "kano"]:
            logger.info(f"Testing {state} agent greeting...")
            result = await self.test_state_specific_greeting(state)
            self.results.append(result)

            status = "✅ PASS" if result.passed else "❌ FAIL"
            logger.info(f"{status} - state_specific_greeting ({state})")
            if not result.passed:
                logger.warning(f"  Reason: {result.failure_reason}")

        # Generate report
        total = len(self.results)
        passed = sum(1 for r in self.results if r.passed)
        failed = total - passed

        return {
            "summary": {
                "total_tests": total,
                "passed": passed,
                "failed": failed,
                "pass_rate": f"{(passed / total) * 100:.1f}%" if total > 0 else "N/A",
            },
            "results": [
                {
                    "test": r.test_name,
                    "state": r.state_tested,
                    "passed": r.passed,
                    "query": r.query[:50] + "..." if len(r.query) > 50 else r.query,
                    "failure_reason": r.failure_reason,
                }
                for r in self.results
            ],
            "isolation_enforced": failed == 0,
        }


async def main():
    """Main entry point."""
    validator = StateIsolationValidator()
    report = await validator.run_all_tests()

    print("\n" + "=" * 60)
    print("STATE ISOLATION TEST REPORT")
    print("=" * 60)
    print(json.dumps(report, indent=2, default=str))
    print("=" * 60)

    if report["isolation_enforced"]:
        print("\n✅ ALL ISOLATION TESTS PASSED - STATE BOUNDARIES ARE ENFORCED")
        return 0
    else:
        print(f"\n❌ {report['summary']['failed']} TESTS FAILED - STATE ISOLATION MAY BE COMPROMISED")
        return 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    exit(exit_code)
