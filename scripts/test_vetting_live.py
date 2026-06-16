#!/usr/bin/env python3
"""
Live Claims Test Script for HIVA AI Vetting Service

Pulls 5 real claims from HIP database and tests the vetting service.
"""

import asyncio
import json
import sys
import time
from datetime import datetime
from typing import List, Dict, Any

import httpx

# Add project paths
sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.connection_manager import get_connection_manager
from app.core.credential_crypto import init_crypto


# Configuration
API_BASE_URL = "http://localhost:8400/api/v1"
API_KEY = "cp_4-2Eobqm9JuQeAVx8-Km0BgxzoDKGyH80vvC3PgfNd4"


async def get_org_connection():
    """Get connection to an org database with claims data."""
    print("🔍 Searching for organization databases with claims data...")

    # Try KADWDC connection (from the investigation report)
    org_id = "a574cd39-19f4-4690-a493-627aa71e11fc"  # KADWDC from investigation

    try:
        manager = get_connection_manager()
        connection = await manager.get_primary_connection(org_id)
        print(f"✅ Connected to KADWDC org database")
        return connection, org_id
    except Exception as e:
        print(f"❌ Failed to connect: {e}")
        return None, None


async def fetch_sample_claims(connection) -> List[Dict[str, Any]]:
    """Fetch 5 diverse claims from the database."""
    print("\n📊 Fetching sample claims...")

    claims = []

    # Query 1: Claims with multiple line items
    sql_multi_items = """
        SELECT DISTINCT c.claim_id, c.enrollee_id, c.claim_date,
               c.total_amount, c.facility_name, c.facility_code,
               COUNT(ci.id) as line_count
        FROM claims c
        LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
        WHERE c.total_amount IS NOT NULL
        GROUP BY c.claim_id, c.enrollee_id, c.claim_date,
                 c.total_amount, c.facility_name, c.facility_code
        HAVING COUNT(ci.id) >= 3
        LIMIT 2
    """

    # Query 2: Claims with drug items
    sql_drug_items = """
        SELECT DISTINCT c.claim_id, c.enrollee_id, c.claim_date,
               c.total_amount, c.facility_name, c.facility_code,
               COUNT(ci.id) as line_count
        FROM claims c
        LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
        WHERE ci.drug_code IS NOT NULL
        LIMIT 1
    """

    # Query 3: High-value claim (potential pricing anomaly)
    sql_high_value = """
        SELECT c.claim_id, c.enrollee_id, c.claim_date,
               c.total_amount, c.facility_name, c.facility_code,
               COUNT(ci.id) as line_count
        FROM claims c
        LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
        WHERE c.total_amount > 50000
        GROUP BY c.claim_id, c.enrollee_id, c.claim_date,
                 c.total_amount, c.facility_name, c.facility_code
        ORDER BY c.total_amount DESC
        LIMIT 1
    """

    # Query 4: General population
    sql_general = """
        SELECT c.claim_id, c.enrollee_id, c.claim_date,
               c.total_amount, c.facility_name, c.facility_code,
               COUNT(ci.id) as line_count
        FROM claims c
        LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
        WHERE c.total_amount IS NOT NULL
        GROUP BY c.claim_id, c.enrollee_id, c.claim_date,
                 c.total_amount, c.facility_name, c.facility_code
        ORDER BY RANDOM()
        LIMIT 1
    """

    queries = [
        ("Multi-item claims", sql_multi_items),
        ("Drug claims", sql_drug_items),
        ("High-value claims", sql_high_value),
        ("General claims", sql_general),
    ]

    for category, sql in queries:
        try:
            print(f"  → Querying {category}...")

            if hasattr(connection, 'fetch'):
                # asyncpg
                rows = await connection.fetch(sql)
                for row in rows:
                    claims.append(dict(row))
            elif hasattr(connection, 'execute'):
                # aiomysql
                async with connection.cursor() as cursor:
                    await cursor.execute(sql)
                    rows = await cursor.fetchall()
                    if rows:
                        columns = [desc[0] for desc in cursor.description]
                        for row in rows:
                            claims.append(dict(zip(columns, row)))

            if len(claims) >= 5:
                break

        except Exception as e:
            print(f"    ⚠️  Query failed: {e}")
            continue

    # Deduplicate by claim_id
    seen = set()
    unique_claims = []
    for claim in claims:
        if claim['claim_id'] not in seen:
            seen.add(claim['claim_id'])
            unique_claims.append(claim)

    return unique_claims[:5]


def print_claim_summary(claims: List[Dict]):
    """Print summary of fetched claims."""
    print("\n" + "="*80)
    print("📋 FETCHED CLAIMS SUMMARY")
    print("="*80)

    for i, claim in enumerate(claims, 1):
        print(f"\n{i}. Claim ID: {claim['claim_id']}")
        print(f"   Enrollee: {claim.get('enrollee_id', 'N/A')}")
        print(f"   Facility: {claim.get('facility_name') or claim.get('facility_code', 'Unknown')}")
        print(f"   Date: {claim.get('claim_date', 'N/A')}")
        print(f"   Amount: ₦{claim.get('total_amount', 0):,.2f}")
        print(f"   Line Items: {claim.get('line_count', 0)}")


async def test_vetting_endpoint(claim_id: str, org_id: str) -> Dict[str, Any]:
    """Call the vetting endpoint for a single claim."""
    url = f"{API_BASE_URL}/vetting/claim"

    payload = {
        "claim_id": claim_id,
        "org_id": org_id,
        "options": {
            "include_ai_recommendation": True,
            "checks": ["price", "dosage", "eligibility", "drug_flags"]
        }
    }

    headers = {
        "X-API-Key": API_KEY,
        "Content-Type": "application/json"
    }

    start_time = time.time()

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.post(url, json=payload, headers=headers)
            elapsed_ms = int((time.time() - start_time) * 1000)

            return {
                "success": response.status_code == 200,
                "status_code": response.status_code,
                "response": response.json() if response.status_code == 200 else response.text,
                "elapsed_ms": elapsed_ms,
                "error": None if response.status_code == 200 else response.text
            }
        except Exception as e:
            elapsed_ms = int((time.time() - start_time) * 1000)
            return {
                "success": False,
                "status_code": None,
                "response": None,
                "elapsed_ms": elapsed_ms,
                "error": str(e)
            }


async def run_live_tests(claims: List[Dict], org_id: str) -> List[Dict]:
    """Run vetting tests for all claims."""
    print("\n" + "="*80)
    print("🚀 TESTING VETTING ENDPOINT")
    print("="*80)

    results = []

    for i, claim in enumerate(claims, 1):
        claim_id = claim['claim_id']
        print(f"\n{i}/5 Testing claim {claim_id}...")

        result = await test_vetting_endpoint(claim_id, org_id)
        result['claim'] = claim
        results.append(result)

        if result['success']:
            vetting_status = result['response'].get('vetting_status', 'UNKNOWN')
            elapsed = result['elapsed_ms']
            print(f"   ✅ Status: {vetting_status} ({elapsed}ms)")
        else:
            print(f"   ❌ Error: {result['error']}")

        # Small delay between requests
        await asyncio.sleep(0.5)

    return results


def generate_markdown_report(results: List[Dict]) -> str:
    """Generate markdown test report."""
    report = []

    report.append("# HIVA AI Vetting Service — Live Claims Test Report")
    report.append("")
    report.append(f"**Date:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    report.append(f"**Claims Tested:** {len(results)}")
    report.append(f"**API Endpoint:** {API_BASE_URL}/vetting/claim")
    report.append("")
    report.append("---")
    report.append("")

    # Summary table
    report.append("## Summary Table")
    report.append("")
    report.append("| # | Claim ID | Facility | Amount | Status | Time (ms) | Result |")
    report.append("|---|----------|----------|--------|--------|-----------|--------|")

    for i, result in enumerate(results, 1):
        claim = result['claim']
        claim_id = claim['claim_id']
        facility = claim.get('facility_name') or claim.get('facility_code', 'Unknown')
        amount = f"₦{claim.get('total_amount', 0):,.2f}"

        if result['success']:
            status = result['response'].get('vetting_status', 'UNKNOWN')
            elapsed = result['elapsed_ms']
            outcome = "✅ Success"
        else:
            status = "ERROR"
            elapsed = result['elapsed_ms']
            outcome = "❌ Failed"

        report.append(f"| {i} | {claim_id} | {facility[:20]} | {amount} | {status} | {elapsed} | {outcome} |")

    report.append("")
    report.append("---")
    report.append("")

    # Detailed results
    report.append("## Detailed Test Results")
    report.append("")

    for i, result in enumerate(results, 1):
        claim = result['claim']

        report.append(f"### {i}. Claim {claim['claim_id']}")
        report.append("")
        report.append(f"**Claim Details:**")
        report.append(f"- Enrollee ID: {claim.get('enrollee_id', 'N/A')}")
        report.append(f"- Facility: {claim.get('facility_name') or claim.get('facility_code', 'Unknown')}")
        report.append(f"- Date: {claim.get('claim_date', 'N/A')}")
        report.append(f"- Submitted Amount: ₦{claim.get('total_amount', 0):,.2f}")
        report.append(f"- Line Items: {claim.get('line_count', 0)}")
        report.append("")

        if result['success']:
            response = result['response']

            report.append(f"**Vetting Result:**")
            report.append(f"- Overall Status: **{response.get('vetting_status', 'UNKNOWN')}**")
            report.append(f"- Response Time: {result['elapsed_ms']}ms")
            report.append("")

            # Checks
            checks = response.get('checks', [])
            if checks:
                report.append(f"**Check Results:** ({len(checks)} checks)")
                report.append("")

                for check in checks:
                    status_emoji = {"PASS": "✅", "QUERY": "⚠️", "FAIL": "❌"}.get(check['status'], "❓")
                    report.append(f"{status_emoji} **{check['check_name']}**: {check['status']}")
                    report.append(f"  - Remark: {check['remark_text']}")

                    if check.get('submitted_value') and check.get('recommended_value'):
                        report.append(f"  - Submitted: {check['submitted_value']}")
                        report.append(f"  - Recommended: {check['recommended_value']}")
                        if check.get('variance'):
                            report.append(f"  - Variance: {check['variance']}")

                    report.append("")

            # AI Recommendation
            ai_rec = response.get('ai_recommendation')
            if ai_rec:
                report.append(f"**AI Recommendation:**")
                report.append(f"- Recommendation: **{ai_rec.get('overall_recommendation', 'N/A')}**")
                report.append(f"- Confidence: {ai_rec.get('confidence', 'N/A')}")
                report.append(f"- Narrative: {ai_rec.get('narrative', 'N/A')}")
                report.append(f"- Generated by: {ai_rec.get('generated_by', 'N/A')}")

                concerns = ai_rec.get('key_concerns', [])
                if concerns:
                    report.append(f"- Key Concerns:")
                    for concern in concerns:
                        report.append(f"  - {concern}")
                report.append("")

            # Summary
            summary = response.get('claim_summary', {})
            if summary:
                report.append(f"**Claim Summary:**")
                report.append(f"- Total Submitted: ₦{summary.get('total_submitted_amount', 0):,.2f}")
                report.append(f"- Total Recommended: ₦{summary.get('total_recommended_amount', 0):,.2f}")
                report.append("")

        else:
            report.append(f"**Error:**")
            report.append(f"- HTTP Status: {result['status_code']}")
            report.append(f"- Error Message: {result['error']}")
            report.append("")

        report.append("---")
        report.append("")

    # Analysis
    report.append("## Analysis")
    report.append("")

    successful = sum(1 for r in results if r['success'])
    failed = len(results) - successful

    report.append(f"**Success Rate:** {successful}/{len(results)} ({successful/len(results)*100:.0f}%)")
    report.append("")

    if successful > 0:
        statuses = {}
        for r in results:
            if r['success']:
                status = r['response'].get('vetting_status', 'UNKNOWN')
                statuses[status] = statuses.get(status, 0) + 1

        report.append(f"**Vetting Status Breakdown:**")
        for status, count in statuses.items():
            report.append(f"- {status}: {count}")
        report.append("")

        # Response times
        times = [r['elapsed_ms'] for r in results if r['success']]
        if times:
            report.append(f"**Response Times:**")
            report.append(f"- Min: {min(times)}ms")
            report.append(f"- Max: {max(times)}ms")
            report.append(f"- Avg: {sum(times)/len(times):.0f}ms")
            report.append("")

    return "\n".join(report)


async def main():
    """Main execution."""
    print("╔═══════════════════════════════════════════════════════════════╗")
    print("║  HIVA AI Vetting Service — Live Claims Test                  ║")
    print("╚═══════════════════════════════════════════════════════════════╝")
    print("")

    # Initialize crypto for connection manager
    try:
        init_crypto(
            master_key_b64="6VWiJXZAVFpeXHN4As4E+H/bkNdiash2arteko5ZHwU=",
            vault_client=None
        )
    except Exception as e:
        print(f"⚠️  Crypto init: {e}")

    # Get database connection
    connection, org_id = await get_org_connection()

    if not connection:
        print("\n❌ Could not connect to any org database")
        print("   Check that org_db_connections are registered")
        return

    # Fetch claims
    claims = await fetch_sample_claims(connection)

    if not claims:
        print("\n❌ No claims found in database")
        return

    print(f"\n✅ Found {len(claims)} claims")
    print_claim_summary(claims)

    # Run tests
    results = await run_live_tests(claims, org_id)

    # Generate report
    report = generate_markdown_report(results)

    # Save report
    report_path = "/opt/hiva/VETTING_LIVE_TEST_REPORT.md"
    with open(report_path, 'w') as f:
        f.write(report)

    print(f"\n✅ Report saved to {report_path}")
    print("\nTest complete!")


if __name__ == "__main__":
    asyncio.run(main())
