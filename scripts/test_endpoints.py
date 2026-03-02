#!/usr/bin/env python3
"""
HIVA Platform - Comprehensive Endpoint Test Suite

This script tests all production endpoints across the HIVA platform:
- Main RAG (:8000) - Provider RAG + Clinical PPH
- Chatbot Platform (:8400) - Multi-tenant state chatbots
- Admin Chat (:8001) - NL-to-SQL analytics
- Claims DCAL (:8300) - Claims automation
- Infrastructure - Qdrant, PostgreSQL, Redis

Usage:
    python test_endpoints.py [--verbose] [--output report.json]

Exit Codes:
    0 - All critical tests passed
    1 - Some tests failed
    2 - Configuration error
"""

import argparse
import asyncio
import json
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urljoin

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError:
    print("Error: requests library required. Install with: pip install requests")
    sys.exit(2)


# =============================================================================
# CONFIGURATION
# =============================================================================

# Service endpoints
ENDPOINTS = {
    "main_rag": "http://localhost:8000",
    "chatbot_platform": "http://localhost:8400",
    "admin_chat": "http://localhost:8001",
    "claims_dcal": "http://localhost:8300",
    "qdrant": "http://localhost:6333",
}

# Test configuration
TIMEOUT = 30  # seconds
RETRIES = 3
BACKOFF = 1  # seconds
RATE_LIMIT_DELAY = 1.5  # seconds between requests to avoid rate limiting

# States for testing
MIGRATED_STATES = ["osun", "zamfa", "abuja", "kano", "kaduna", "kogi", "rivers", "sokoto", "adamawa"]


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class TestResult:
    """Result of a single endpoint test."""
    endpoint: str
    method: str
    url: str
    status_code: int
    response_time_ms: float
    passed: bool
    expected_status: int
    response_snippet: str = ""
    error_message: str = ""
    auth_required: bool = False
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "endpoint": self.endpoint,
            "method": self.method,
            "url": self.url,
            "status_code": self.status_code,
            "expected_status": self.expected_status,
            "response_time_ms": round(self.response_time_ms, 2),
            "passed": self.passed,
            "response_snippet": self.response_snippet[:200] if self.response_snippet else "",
            "error_message": self.error_message,
            "auth_required": self.auth_required,
            "notes": self.notes,
        }


@dataclass
class TestReport:
    """Complete test report."""
    timestamp: str
    total_tests: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    results: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)

    def add_result(self, result: TestResult):
        self.results.append(result)
        self.total_tests += 1
        if result.passed:
            self.passed += 1
        else:
            self.failed += 1

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "total_tests": self.total_tests,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "summary": self.summary,
            "results": [r.to_dict() for r in self.results],
        }


# =============================================================================
# HTTP CLIENT
# =============================================================================

class HTTPClient:
    """HTTP client with retry logic."""

    def __init__(self, timeout: int = TIMEOUT, retries: int = RETRIES):
        self.session = requests.Session()
        retry_strategy = Retry(
            total=retries,
            backoff_factor=BACKOFF,
            status_forcelist=[500, 502, 503, 504],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.timeout = timeout

    def request(
        self,
        method: str,
        url: str,
        headers: Optional[dict] = None,
        json_data: Optional[dict] = None,
        expected_status: int = 200,
    ) -> TestResult:
        """Execute HTTP request and return TestResult."""
        start_time = time.time()
        status_code = 0
        response_text = ""
        error_message = ""

        try:
            kwargs = {"timeout": self.timeout, "headers": headers or {}}
            if json_data:
                kwargs["json"] = json_data

            response = self.session.request(method, url, **kwargs)
            status_code = response.status_code
            response_text = response.text

        except requests.exceptions.ConnectionError as e:
            error_message = f"Connection error: {str(e)}"
            status_code = 0
        except requests.exceptions.Timeout as e:
            error_message = f"Timeout error: {str(e)}"
            status_code = 0
        except Exception as e:
            error_message = f"Error: {str(e)}"
            status_code = 0

        response_time = (time.time() - start_time) * 1000

        # Determine if test passed
        passed = status_code == expected_status

        # Extract response snippet
        snippet = ""
        if response_text:
            try:
                json_response = json.loads(response_text)
                snippet = json.dumps(json_response, indent=2)[:500]
            except:
                snippet = response_text[:200]

        return TestResult(
            endpoint=f"{method} {url}",
            method=method,
            url=url,
            status_code=status_code,
            response_time_ms=response_time,
            passed=passed,
            expected_status=expected_status,
            response_snippet=snippet,
            error_message=error_message,
        )

    def close(self):
        self.session.close()


# =============================================================================
# TEST SUITES
# =============================================================================

class MainRAGTests:
    """Tests for Main RAG Service (:8000)."""

    def __init__(self, client: HTTPClient, base_url: str):
        self.client = client
        self.base_url = base_url

    def run_all(self) -> list[TestResult]:
        """Run all Main RAG tests."""
        results = []
        results.extend(self.test_health_endpoints())
        results.extend(self.test_provider_rag())
        results.extend(self.test_clinical_pph())
        results.extend(self.test_legacy_chat())
        results.extend(self.test_deprecated_state_routes())
        return results

    def test_health_endpoints(self) -> list[TestResult]:
        """Test health and root endpoints."""
        results = []

        # Root endpoint
        results.append(self.client.request(
            "GET", f"{self.base_url}/",
            expected_status=200
        ))

        # Health endpoint
        result = self.client.request(
            "GET", f"{self.base_url}/health",
            expected_status=200
        )
        result.endpoint = "Main RAG - Health Check"
        results.append(result)

        # Docs endpoint
        results.append(self.client.request(
            "GET", f"{self.base_url}/docs",
            expected_status=200
        ))

        return results

    def test_provider_rag(self) -> list[TestResult]:
        """Test Provider RAG endpoints."""
        results = []

        # Provider health
        result = self.client.request(
            "GET", f"{self.base_url}/api/v1/providers/health",
            expected_status=200
        )
        result.endpoint = "Provider RAG - Health"
        results.append(result)

        # Provider query
        result = self.client.request(
            "POST", f"{self.base_url}/api/v1/providers/ask",
            json_data={"query": "What providers are available?", "top_k": 3},
            expected_status=200
        )
        result.endpoint = "Provider RAG - Query"
        results.append(result)

        # Provider stream (compatibility)
        result = self.client.request(
            "POST", f"{self.base_url}/api/v1/providers/stream",
            json_data={"query": "test", "session_id": str(uuid.uuid4())},
            expected_status=200
        )
        result.endpoint = "Provider RAG - Stream (compat)"
        results.append(result)

        # Provider backward compat endpoint
        result = self.client.request(
            "POST", f"{self.base_url}/api/v1/providers",
            json_data={"query": "test"},
            expected_status=200
        )
        result.endpoint = "Provider RAG - Backward Compat"
        results.append(result)

        return results

    def test_clinical_pph(self) -> list[TestResult]:
        """Test Clinical PPH endpoints."""
        results = []

        # Clinical PPH health
        result = self.client.request(
            "GET", f"{self.base_url}/api/v1/clinical-pph/health",
            expected_status=200
        )
        result.endpoint = "Clinical PPH - Health"
        results.append(result)

        # Clinical PPH query
        result = self.client.request(
            "POST", f"{self.base_url}/api/v1/clinical-pph/ask",
            json_data={"query": "What is PPH?", "session_id": str(uuid.uuid4())},
            expected_status=200
        )
        result.endpoint = "Clinical PPH - Query"
        results.append(result)

        return results

    def test_legacy_chat(self) -> list[TestResult]:
        """Test legacy chat endpoints."""
        results = []

        # Legacy chat
        result = self.client.request(
            "POST", f"{self.base_url}/api/chat",
            json_data={"query": "test", "session_id": str(uuid.uuid4())},
            expected_status=200
        )
        result.endpoint = "Legacy Chat - /api/chat"
        results.append(result)

        # Legacy stream
        result = self.client.request(
            "POST", f"{self.base_url}/api/v1/stream",
            json_data={"query": "test", "session_id": str(uuid.uuid4())},
            expected_status=200
        )
        result.endpoint = "Legacy Stream - /api/v1/stream"
        results.append(result)

        return results

    def test_deprecated_state_routes(self) -> list[TestResult]:
        """Test that state routes return 404 (migrated to :8400)."""
        results = []

        for state in ["osun", "zamfa", "kano"]:  # Sample 3 states
            # Query endpoint
            result = self.client.request(
                "POST", f"{self.base_url}/api/v1/states/{state}/query",
                json_data={"query": "test"},
                expected_status=404
            )
            result.endpoint = f"Deprecated State Route - {state}/query (expect 404)"
            results.append(result)

            # Health endpoint
            result = self.client.request(
                "GET", f"{self.base_url}/api/v1/states/{state}/health",
                expected_status=404
            )
            result.endpoint = f"Deprecated State Route - {state}/health (expect 404)"
            results.append(result)

        return results


class ChatbotPlatformTests:
    """Tests for Chatbot Platform (:8400)."""

    def __init__(self, client: HTTPClient, base_url: str):
        self.client = client
        self.base_url = base_url

    def run_all(self) -> list[TestResult]:
        """Run all Chatbot Platform tests."""
        results = []
        results.extend(self.test_core_endpoints())
        results.extend(self.test_public_chat_endpoints())
        results.extend(self.test_widget_endpoints())
        results.extend(self.test_organizations_endpoints())
        results.extend(self.test_chatbots_endpoints())
        return results

    def test_core_endpoints(self) -> list[TestResult]:
        """Test core platform endpoints."""
        results = []

        # Root
        result = self.client.request(
            "GET", f"{self.base_url}/",
            expected_status=200
        )
        result.endpoint = "Platform - Root"
        results.append(result)

        # Health
        result = self.client.request(
            "GET", f"{self.base_url}/api/v1/health",
            expected_status=200
        )
        result.endpoint = "Platform - Health"
        results.append(result)

        # Docs
        result = self.client.request(
            "GET", f"{self.base_url}/docs",
            expected_status=200
        )
        result.endpoint = "Platform - API Docs"
        results.append(result)

        return results

    def test_public_chat_endpoints(self) -> list[TestResult]:
        """Test public chat endpoints (no auth)."""
        results = []

        # Sample chatbot configs (add delays to avoid rate limiting)
        for slug in ["osun", "zamfara"]:
            import time
            time.sleep(RATE_LIMIT_DELAY)
            # Config endpoint
            result = self.client.request(
                "GET", f"{self.base_url}/api/v1/chat/{slug}/config",
                expected_status=200
            )
            result.endpoint = f"Public Chat - {slug}/config"
            results.append(result)

            # Conversation start
            result = self.client.request(
                "POST", f"{self.base_url}/api/v1/chat/{slug}/conversations",
                json_data={"external_user_id": "test-user", "channel": "web"},
                expected_status=200
            )
            result.endpoint = f"Public Chat - {slug}/conversations (start)"
            results.append(result)

        return results

    def test_widget_endpoints(self) -> list[TestResult]:
        """Test widget embed endpoints."""
        results = []

        import time
        for slug in ["osun", "zamfara"]:
            time.sleep(RATE_LIMIT_DELAY)
            # Embed JS
            result = self.client.request(
                "GET", f"{self.base_url}/api/v1/widget/{slug}/embed.js",
                expected_status=200
            )
            result.endpoint = f"Widget - {slug}/embed.js"
            results.append(result)

            # Config JSON
            result = self.client.request(
                "GET", f"{self.base_url}/api/v1/widget/{slug}/config.json",
                expected_status=200
            )
            result.endpoint = f"Widget - {slug}/config.json"
            results.append(result)

        return results

    def test_organizations_endpoints(self) -> list[TestResult]:
        """Test organization management endpoints (requires auth)."""
        results = []

        # List organizations (should require auth)
        result = self.client.request(
            "GET", f"{self.base_url}/api/v1/organizations",
            expected_status=401  # Expect unauthorized without key
        )
        result.endpoint = "Organizations - List (expect 401)"
        result.auth_required = True
        results.append(result)

        # Create organization (should require auth)
        result = self.client.request(
            "POST", f"{self.base_url}/api/v1/organizations",
            json_data={"name": "Test Org", "state_code": "TS"},
            expected_status=401
        )
        result.endpoint = "Organizations - Create (expect 401)"
        result.auth_required = True
        results.append(result)

        return results

    def test_chatbots_endpoints(self) -> list[TestResult]:
        """Test chatbot management endpoints (requires auth)."""
        results = []

        # List chatbots (should require auth)
        result = self.client.request(
            "GET", f"{self.base_url}/api/v1/chatbots",
            expected_status=401
        )
        result.endpoint = "Chatbots - List (expect 401)"
        result.auth_required = True
        results.append(result)

        return results


class InfrastructureTests:
    """Tests for infrastructure services."""

    def __init__(self, client: HTTPClient):
        self.client = client

    def run_all(self) -> list[TestResult]:
        """Run all infrastructure tests."""
        results = []
        results.extend(self.test_qdrant())
        results.extend(self.test_admin_chat())
        results.extend(self.test_claims_dcal())
        return results

    def test_qdrant(self) -> list[TestResult]:
        """Test Qdrant vector database."""
        results = []

        # Health check
        result = self.client.request(
            "GET", f"{ENDPOINTS['qdrant']}/healthz",
            expected_status=200
        )
        result.endpoint = "Qdrant - Health"
        results.append(result)

        # List collections
        result = self.client.request(
            "GET", f"{ENDPOINTS['qdrant']}/collections",
            expected_status=200
        )
        result.endpoint = "Qdrant - List Collections"
        results.append(result)

        return results

    def test_admin_chat(self) -> list[TestResult]:
        """Test Admin Chat service (:8001)."""
        results = []

        # Health check
        result = self.client.request(
            "GET", f"{ENDPOINTS['admin_chat']}/health",
            expected_status=200
        )
        result.endpoint = "Admin Chat - Health"
        result.notes = "May fail if service not running"
        results.append(result)

        # Root
        result = self.client.request(
            "GET", f"{ENDPOINTS['admin_chat']}/",
            expected_status=200
        )
        result.endpoint = "Admin Chat - Root"
        result.notes = "May fail if service not running"
        results.append(result)

        return results

    def test_claims_dcal(self) -> list[TestResult]:
        """Test Claims DCAL service (:8300)."""
        results = []

        # Health check
        result = self.client.request(
            "GET", f"{ENDPOINTS['claims_dcal']}/health",
            expected_status=200
        )
        result.endpoint = "Claims DCAL - Health"
        result.notes = "May fail if service not running"
        results.append(result)

        # Root
        result = self.client.request(
            "GET", f"{ENDPOINTS['claims_dcal']}/",
            expected_status=200
        )
        result.endpoint = "Claims DCAL - Root"
        result.notes = "May fail if service not running"
        results.append(result)

        # API Info
        result = self.client.request(
            "GET", f"{ENDPOINTS['claims_dcal']}/api/info",
            expected_status=200
        )
        result.endpoint = "Claims DCAL - API Info"
        result.notes = "May fail if service not running"
        results.append(result)

        return results


# =============================================================================
# REPORTING
# =============================================================================

def print_report(report: TestReport, verbose: bool = False):
    """Print test report to console."""
    print("\n" + "=" * 80)
    print("HIVA PLATFORM - ENDPOINT TEST REPORT")
    print("=" * 80)
    print(f"Timestamp: {report.timestamp}")
    print(f"Total Tests: {report.total_tests}")
    print(f"Passed: {report.passed} ✓")
    print(f"Failed: {report.failed} ✗")
    print(f"Skipped: {report.skipped}")
    print(f"Success Rate: {(report.passed / report.total_tests * 100):.1f}%" if report.total_tests > 0 else "N/A")
    print("=" * 80)

    # Group results by category
    categories = {}
    for result in report.results:
        category = result.endpoint.split(" - ")[0] if " - " in result.endpoint else "Other"
        if category not in categories:
            categories[category] = []
        categories[category].append(result)

    for category, results in categories.items():
        print(f"\n{category}")
        print("-" * 80)
        for result in results:
            status = "✓ PASS" if result.passed else "✗ FAIL"
            print(f"  {status} | {result.endpoint}")
            print(f"       {result.method} {result.url}")
            print(f"       Status: {result.status_code} (expected {result.expected_status})")
            print(f"       Time: {result.response_time_ms:.2f}ms")
            if result.error_message:
                print(f"       Error: {result.error_message}")
            if verbose and result.response_snippet:
                print(f"       Response: {result.response_snippet[:100]}...")
            print()

    print("=" * 80)


def save_json_report(report: TestReport, filename: str):
    """Save report to JSON file."""
    with open(filename, "w") as f:
        json.dump(report.to_dict(), f, indent=2)
    print(f"\nReport saved to: {filename}")


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="HIVA Platform Endpoint Tests")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    parser.add_argument("--output", "-o", help="Save JSON report to file")
    parser.add_argument("--service", "-s", choices=["main", "platform", "infra", "all"],
                        default="all", help="Test specific service only")
    args = parser.parse_args()

    # Create report
    report = TestReport(timestamp=datetime.utcnow().isoformat())

    # Create HTTP client
    client = HTTPClient()

    try:
        # Run tests based on service selection
        if args.service in ["main", "all"]:
            print("Testing Main RAG Service (:8000)...")
            main_rag = MainRAGTests(client, ENDPOINTS["main_rag"])
            for result in main_rag.run_all():
                report.add_result(result)

        if args.service in ["platform", "all"]:
            print("Testing Chatbot Platform (:8400)...")
            platform = ChatbotPlatformTests(client, ENDPOINTS["chatbot_platform"])
            for result in platform.run_all():
                report.add_result(result)

        if args.service in ["infra", "all"]:
            print("Testing Infrastructure Services...")
            infra = InfrastructureTests(client)
            for result in infra.run_all():
                report.add_result(result)

    finally:
        client.close()

    # Print report
    print_report(report, verbose=args.verbose)

    # Save JSON report if requested
    if args.output:
        save_json_report(report, args.output)

    # Exit with appropriate code
    return 0 if report.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
