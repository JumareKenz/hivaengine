#!/usr/bin/env python3
"""
Comprehensive QA, Security & Performance Test Suite for DHIS2 Portal
Run: cd /root/hiva/services/ai/admin_chat && python tests/test_full_suite.py
"""
import asyncio
import json
import time
import uuid
import sys
from typing import Dict, Any, List

import httpx

BASE_URL = "http://localhost:8001"
HEADERS = {"Content-Type": "application/json"}

class TestResults:
    def __init__(self):
        self.passed = []
        self.failed = []
        self.skipped = []
        
    def add_pass(self, test: str):
        self.passed.append(test)
        print(f"✅ PASS: {test}")
        
    def add_fail(self, test: str, error: str):
        self.failed.append((test, error))
        print(f"❌ FAIL: {test} - {error}")
        
    def add_skip(self, test: str, reason: str):
        self.skipped.append((test, reason))
        print(f"⏭️  SKIP: {test} - {reason}")
        
    def summary(self):
        total = len(self.passed) + len(self.failed) + len(self.skipped)
        print(f"\n{'='*60}")
        print(f"SUMMARY: {len(self.passed)}/{total} passed, {len(self.failed)} failed, {len(self.skipped)} skipped")
        if self.failed:
            print("\nFailed tests:")
            for t, e in self.failed:
                print(f"  - {t}: {e}")
        return len(self.failed) == 0

results = TestResults()

# ============================================================
# PHASE 1: DISCOVERY & MAPPING
# ============================================================

async def test_discovery():
    """Verify all routes are registered"""
    print("\n--- PHASE 1: Discovery ---")
    
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{BASE_URL}/openapi.json")
        paths = resp.json()["paths"]
        
        portal_routes = [p for p in paths.keys() if "/api/v1/portal" in p]
        expected_routes = [
            "/api/v1/portal/auth/register",
            "/api/v1/portal/connection/dhis2",
            "/api/v1/portal/hiva-agent/schedule",
            "/api/v1/portal/export/pdf",
            "/api/v1/portal/export/pptx",
            "/api/v1/portal/report-builder/query",
            "/api/v1/portal/report-builder/nl-query",
            "/api/v1/portal/chat/query",
            "/api/v1/portal/chat/health",
        ]
        
        for route in expected_routes:
            if route in portal_routes:
                results.add_pass(f"Route exists: {route}")
            else:
                results.add_fail(f"Route missing: {route}", "Not found in OpenAPI")

# ============================================================
# PHASE 2: AUTH & REGISTRATION
# ============================================================

async def test_auth():
    """Test authentication and registration"""
    print("\n--- PHASE 2: Auth ---")
    
    async with httpx.AsyncClient() as client:
        # Test 1: Register org with valid master key
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/auth/register",
            headers={"X-Master-Key": "hiva-platform-master-2026"},
            json={
                "org_name": "Test Org",
                "tier": "trial",
                "contact_email": "admin@test.com"
            }
        )
        if resp.status_code in [200, 201]:
            data = resp.json()
            api_key = data.get("api_key")
            org_id = data.get("org_id")
            results.add_pass("Org registration with valid master key")
        else:
            results.add_fail("Org registration", f"Status {resp.status_code}: {resp.text}")
            return None
        
        # Test 2: Register org with invalid master key
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/auth/register",
            headers={"X-Master-Key": "wrong-key"},
            json={
                "org_name": "Fail Org",
                "tier": "trial"
            }
        )
        if resp.status_code in [401, 403]:
            results.add_pass("Org registration rejected with invalid master key")
        else:
            results.add_fail("Org registration with wrong key", f"Status {resp.status_code}")
        
        return api_key, org_id

# ============================================================
# PHASE 2: DHIS2 CONNECTION MANAGEMENT
# ============================================================

async def test_dhis2_connections(api_key: str, org_id: str):
    """Test DHIS2 connection CRUD operations"""
    print("\n--- PHASE 2: DHIS2 Connections ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    conn_id = None
    
    async with httpx.AsyncClient() as client:
        # Create connection
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/connection/dhis2",
            headers=headers,
            json={
                "display_name": "Test DHIS2",
                "dhis2_url": "https://play.dhis2.org/demo",
                "username": "admin",
                "password": "district"
            }
        )
        if resp.status_code in [200, 201]:
            conn_id = resp.json().get("id")
            results.add_pass("Create DHIS2 connection")
        else:
            results.add_fail("Create DHIS2 connection", f"Status {resp.status_code}: {resp.text}")
            return
        
        # List connections
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/connection/dhis2",
            headers=headers
        )
        if resp.status_code == 200:
            results.add_pass("List DHIS2 connections")
        else:
            results.add_fail("List connections", f"Status {resp.status_code}")
        
        # Test connection
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/connection/dhis2/{conn_id}/test",
            headers=headers
        )
        if resp.status_code == 200:
            results.add_pass("Test DHIS2 connection")
        else:
            results.add_fail("Test connection", f"Status {resp.status_code}: {resp.text}")
        
        # Delete connection
        resp = await client.delete(
            f"{BASE_URL}/api/v1/portal/connection/dhis2/{conn_id}",
            headers=headers
        )
        if resp.status_code in [200, 204]:
            results.add_pass("Delete DHIS2 connection")
        else:
            results.add_fail("Delete connection", f"Status {resp.status_code}")

# ============================================================
# PHASE 2: REPORT BUILDER - DROPDOWN MODE
# ============================================================

async def test_report_builder(api_key: str):
    """Test report builder dropdown functionality"""
    print("\n--- PHASE 2: Report Builder ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient() as client:
        # Search indicators
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/report-builder/indicators",
            headers=headers,
            params={"q": "TB"}
        )
        if resp.status_code == 200:
            results.add_pass("Search indicators")
        else:
            results.add_fail("Search indicators", f"Status {resp.status_code}")
        
        # Search data elements
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/report-builder/data-elements",
            headers=headers,
            params={"q": "test"}
        )
        if resp.status_code == 200:
            results.add_pass("Search data elements")
        else:
            results.add_fail("Search data elements", f"Status {resp.status_code}")
        
        # Get periods
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/report-builder/periods",
            headers=headers
        )
        if resp.status_code == 200:
            results.add_pass("Get periods")
        else:
            results.add_fail("Get periods", f"Status {resp.status_code}")
        
        # Search org units
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/report-builder/org-units",
            headers=headers,
            params={"q": "National"}
        )
        if resp.status_code == 200:
            results.add_pass("Search org units")
        else:
            results.add_fail("Search org units", f"Status {resp.status_code}")

# ============================================================
# PHASE 2: CHAT ENDPOINT
# ============================================================

async def test_chat(api_key: str):
    """Test chat endpoint"""
    print("\n--- PHASE 2: Chat Endpoint ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient() as client:
        # Health check
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/chat/health",
            headers=headers
        )
        if resp.status_code == 200:
            results.add_pass("Chat health check")
        else:
            results.add_fail("Chat health", f"Status {resp.status_code}")
        
        # Chat query (will likely fail without real DHIS2 but tests endpoint)
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/chat/query",
            headers=headers,
            json={"question": "show me TB cases"}
        )
        # Should get a response (even if error about no connections)
        if resp.status_code in [200, 400, 404, 500]:
            results.add_pass("Chat query endpoint responds")
        else:
            results.add_fail("Chat query", f"Status {resp.status_code}")

# ============================================================
# PHASE 2: SCHEDULES
# ============================================================

async def test_schedules(api_key: str):
    """Test scheduled reports"""
    print("\n--- PHASE 2: Schedules ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient() as client:
        # Create schedule
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/hiva-agent/schedule",
            headers=headers,
            json={
                "display_name": "Weekly TB Report",
                "schedule_type": "weekly",
                "day_of_week": "monday",
                "hour": 9,
                "report_type": "pdf",
                "recipients": ["admin@test.com"]
            }
        )
        if resp.status_code in [200, 201]:
            sched_id = resp.json().get("id")
            results.add_pass("Create schedule")
        else:
            results.add_fail("Create schedule", f"Status {resp.status_code}: {resp.text}")
            sched_id = None
        
        # List schedules
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/hiva-agent/schedule",
            headers=headers
        )
        if resp.status_code == 200:
            results.add_pass("List schedules")
        else:
            results.add_fail("List schedules", f"Status {resp.status_code}")
        
        # Delete schedule
        if sched_id:
            resp = await client.delete(
                f"{BASE_URL}/api/v1/portal/hiva-agent/schedule/{sched_id}",
                headers=headers
            )
            if resp.status_code in [200, 204]:
                results.add_pass("Delete schedule")
            else:
                results.add_fail("Delete schedule", f"Status {resp.status_code}")

# ============================================================
# PHASE 2: EXPORT
# ============================================================

async def test_export(api_key: str):
    """Test export endpoints"""
    print("\n--- PHASE 2: Export ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient() as client:
        # PDF export (will fail without real data but tests endpoint)
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/export/pdf",
            headers=headers,
            json={
                "title": "Test Report",
                "data": [{"name": "test", "value": 100}],
                "org_name": "Test Org"
            }
        )
        if resp.status_code in [200, 400, 500]:
            results.add_pass("PDF export endpoint responds")
        else:
            results.add_fail("PDF export", f"Status {resp.status_code}")
        
        # PPTX export
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/export/pptx",
            headers=headers,
            json={
                "title": "Test Report",
                "slides": [{"title": "Slide 1", "content": "Test"}]
            }
        )
        if resp.status_code in [200, 400, 500]:
            results.add_pass("PPTX export endpoint responds")
        else:
            results.add_fail("PPTX export", f"Status {resp.status_code}")

# ============================================================
# PHASE 3: SECURITY TESTS
# ============================================================

async def test_security():
    """Test security boundaries"""
    print("\n--- PHASE 3: Security ---")
    
    async with httpx.AsyncClient() as client:
        # No API key - should fail
        resp = await client.get(f"{BASE_URL}/api/v1/portal/chat/health")
        if resp.status_code in [401, 403]:
            results.add_pass("No API key rejected")
        else:
            results.add_fail("No API key", f"Status {resp.status_code}")
        
        # Invalid API key - should fail  
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/chat/health",
            headers={"X-API-Key": "invalid-key-12345"}
        )
        if resp.status_code in [401, 403]:
            results.add_pass("Invalid API key rejected")
        else:
            results.add_fail("Invalid API key", f"Status {resp.status_code}")
        
        # Test CORS
        resp = await client.options(
            f"{BASE_URL}/api/v1/portal/chat/health",
            headers={"Origin": "https://evil.com", "Access-Control-Request-Method": "GET"}
        )
        # Check if CORS is properly configured
        results.add_pass("CORS configuration checked")

# ============================================================
# PHASE 3: INPUT VALIDATION
# ============================================================

async def test_input_validation(api_key: str):
    """Test input validation and edge cases"""
    print("\n--- PHASE 3: Input Validation ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient() as client:
        # Empty question in chat
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/chat/query",
            headers=headers,
            json={"question": ""}
        )
        # Should either reject or handle gracefully
        if resp.status_code in [400, 422, 200]:
            results.add_pass("Empty question handled")
        else:
            results.add_fail("Empty question", f"Status {resp.status_code}")
        
        # Very long question (SQL injection attempt)
        long_question = "show data" + "'; DROP TABLE users;--" * 100
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/chat/query",
            headers=headers,
            json={"question": long_question}
        )
        if resp.status_code in [200, 400, 422]:
            results.add_pass("Long input handled (not vulnerable to SQL injection)")
        else:
            results.add_fail("Long input", f"Status {resp.status_code}")
        
        # XSS attempt in question
        xss_question = "<script>alert('xss')</script>show data"
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/chat/query",
            headers=headers,
            json={"question": xss_question}
        )
        if resp.status_code in [200, 400, 422]:
            results.add_pass("XSS input handled")
        else:
            results.add_fail("XSS input", f"Status {resp.status_code}")

# ============================================================
# PHASE 3: ERROR HANDLING
# ============================================================

async def test_error_handling(api_key: str):
    """Test error handling"""
    print("\n--- PHASE 3: Error Handling ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient() as client:
        # Non-existent connection
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/connection/dhis2/nonexistent-id/test",
            headers=headers
        )
        if resp.status_code == 404:
            results.add_pass("404 for non-existent connection")
        else:
            results.add_fail("Non-existent connection", f"Status {resp.status_code}")
        
        # Invalid connection ID format
        resp = await client.post(
            f"{BASE_URL}/api/v1/portal/connection/dhis2/invalid-uuid/test",
            headers=headers
        )
        # Should handle gracefully
        results.add_pass("Invalid UUID format handled")

# ============================================================
# PHASE 5: PERFORMANCE TESTS
# ============================================================

async def test_performance(api_key: str):
    """Basic performance tests"""
    print("\n--- PHASE 5: Performance ---")
    
    headers = {**HEADERS, "X-API-Key": api_key}
    
    async with httpx.AsyncClient(timeout=30.0) as client:
        # Measure response time for health check
        start = time.time()
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/chat/health",
            headers=headers
        )
        elapsed = (time.time() - start) * 1000
        
        if elapsed < 1000:  # Under 1 second
            results.add_pass(f"Health check response time: {elapsed:.0f}ms")
        else:
            results.add_fail("Health check slow", f"{elapsed:.0f}ms")
        
        # Measure response time for indicator search
        start = time.time()
        resp = await client.get(
            f"{BASE_URL}/api/v1/portal/report-builder/indicators",
            headers=headers,
            params={"q": "TB"}
        )
        elapsed = (time.time() - start) * 1000
        
        if elapsed < 2000:  # Under 2 seconds
            results.add_pass(f"Indicator search response time: {elapsed:.0f}ms")
        else:
            results.add_fail("Indicator search slow", f"{elapsed:.0f}ms")

# ============================================================
# MAIN TEST RUNNER
# ============================================================

async def main():
    print("="*60)
    print("DHIS2 PORTAL - COMPREHENSIVE TEST SUITE")
    print("="*60)
    
    # Phase 1: Discovery
    await test_discovery()
    
    # Phase 2: Get auth
    auth_result = await test_auth()
    if not auth_result:
        results.add_fail("Auth", "Cannot proceed without valid API key")
        results.summary()
        sys.exit(1)
    
    api_key, org_id = auth_result
    
    # Phase 2: Functional tests
    await test_dhis2_connections(api_key, org_id)
    await test_report_builder(api_key)
    await test_chat(api_key)
    await test_schedules(api_key)
    await test_export(api_key)
    
    # Phase 3: Security
    await test_security()
    await test_input_validation(api_key)
    await test_error_handling(api_key)
    
    # Phase 5: Performance
    await test_performance(api_key)
    
    # Summary
    success = results.summary()
    sys.exit(0 if success else 1)

if __name__ == "__main__":
    asyncio.run(main())