#!/usr/bin/env python3
"""
Direct Database Vetting Test
Tests vetting service using direct HIP MySQL connection
"""

import asyncio
import json
import sys
from datetime import datetime
from typing import List, Dict, Any
import aiomysql

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.services.vetting.engine import VettingEngine
from app.services.vetting.data_loader import VettingDataLoader

# HIP Database Connection (from admin_chat .env)
HIP_DB_CONFIG = {
    "host": "claimify-api.hayokmedicare.ng",
    "port": 3306,
    "db": "hip",
    "user": "hipnanle",
    "password": "NSanle657.",
}


async def get_hip_connection():
    """Create direct MySQL connection to HIP database."""
    print("🔌 Connecting to HIP database...")
    try:
        conn = await aiomysql.connect(
            host=HIP_DB_CONFIG["host"],
            port=HIP_DB_CONFIG["port"],
            db=HIP_DB_CONFIG["db"],
            user=HIP_DB_CONFIG["user"],
            password=HIP_DB_CONFIG["password"],
            autocommit=True,
        )
        print("✅ Connected to HIP MySQL database")
        return conn
    except Exception as e:
        print(f"❌ Failed to connect: {e}")
        return None


async def fetch_sample_claims(connection) -> List[Dict[str, Any]]:
    """Fetch 5 diverse claims from HIP database."""
    print("\n📊 Fetching sample claims...")

    claims = []

    # Query for diverse claims
    queries = [
        # Multi-item claims
        ("""
            SELECT c.claim_id, c.enrollee_id, c.claim_date,
                   c.total_amount, c.facility_name, c.facility_code,
                   COUNT(ci.id) as line_count
            FROM claims c
            LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
            WHERE c.total_amount IS NOT NULL
            GROUP BY c.claim_id
            HAVING COUNT(ci.id) >= 2
            LIMIT 2
        """, "Multi-item claims"),

        # High value claims
        ("""
            SELECT c.claim_id, c.enrollee_id, c.claim_date,
                   c.total_amount, c.facility_name, c.facility_code,
                   COUNT(ci.id) as line_count
            FROM claims c
            LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
            WHERE c.total_amount > 10000
            GROUP BY c.claim_id
            ORDER BY c.total_amount DESC
            LIMIT 1
        """, "High-value claim"),

        # General claims
        ("""
            SELECT c.claim_id, c.enrollee_id, c.claim_date,
                   c.total_amount, c.facility_name, c.facility_code,
                   COUNT(ci.id) as line_count
            FROM claims c
            LEFT JOIN claim_items ci ON c.claim_id = ci.claim_id
            WHERE c.total_amount IS NOT NULL
            GROUP BY c.claim_id
            ORDER BY RAND()
            LIMIT 2
        """, "Random claims"),
    ]

    async with connection.cursor(aiomysql.DictCursor) as cursor:
        for sql, description in queries:
            try:
                print(f"  → Querying {description}...")
                await cursor.execute(sql)
                rows = await cursor.fetchall()
                claims.extend(rows)

                if len(claims) >= 5:
                    break
            except Exception as e:
                print(f"    ⚠️  Query failed: {e}")
                continue

    # Deduplicate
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


async def test_vetting_direct(claim_id: str, connection) -> Dict[str, Any]:
    """Test vetting engine directly with database connection."""
    print(f"\n🔍 Testing claim {claim_id}...")

    try:
        engine = VettingEngine()

        # Run vetting
        result = await engine.vet_claim(
            claim_id=claim_id,
            org_id="test-org",
            connection=connection,
            options={
                "include_ai_recommendation": False,  # Skip AI for faster testing
                "checks": ["price", "dosage", "eligibility", "drug_flags"],
            }
        )

        print(f"   ✅ Status: {result['vetting_status']}")
        return {
            "success": True,
            "result": result,
            "error": None,
        }

    except Exception as e:
        print(f"   ❌ Error: {str(e)[:100]}")
        return {
            "success": False,
            "result": None,
            "error": str(e),
        }


def generate_markdown_report(claims: List[Dict], results: List[Dict]) -> str:
    """Generate markdown report."""
    report = []

    report.append("# HIVA AI Vetting Service — Live Claims Test Report")
    report.append("")
    report.append(f"**Date:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    report.append(f"**Claims Tested:** {len(claims)}")
    report.append(f"**Database:** HIP MySQL (claimify-api.hayokmedicare.ng)")
    report.append("")
    report.append("---")
    report.append("")

    # Summary
    report.append("## Summary")
    report.append("")

    successful = sum(1 for r in results if r['success'])
    report.append(f"**Success Rate:** {successful}/{len(results)}")
    report.append("")

    if successful > 0:
        statuses = {}
        for r in results:
            if r['success']:
                status = r['result'].get('vetting_status', 'UNKNOWN')
                statuses[status] = statuses.get(status, 0) + 1

        report.append("**Vetting Status Breakdown:**")
        for status, count in statuses.items():
            report.append(f"- {status}: {count}")
        report.append("")

    # Summary table
    report.append("## Test Results")
    report.append("")
    report.append("| # | Claim ID | Facility | Amount | Status | Checks | Result |")
    report.append("|---|----------|----------|--------|--------|--------|--------|")

    for i, (claim, result) in enumerate(zip(claims, results), 1):
        claim_id = claim['claim_id']
        facility = (claim.get('facility_name') or claim.get('facility_code', 'Unknown'))[:20]
        amount = f"₦{claim.get('total_amount', 0):,.0f}"

        if result['success']:
            status = result['result'].get('vetting_status', 'UNKNOWN')
            checks = len(result['result'].get('checks', []))
            outcome = "✅"
        else:
            status = "ERROR"
            checks = 0
            outcome = "❌"

        report.append(f"| {i} | {claim_id} | {facility} | {amount} | {status} | {checks} | {outcome} |")

    report.append("")
    report.append("---")
    report.append("")

    # Detailed results
    report.append("## Detailed Results")
    report.append("")

    for i, (claim, result) in enumerate(zip(claims, results), 1):
        report.append(f"### {i}. Claim {claim['claim_id']}")
        report.append("")

        report.append("**Claim Details:**")
        report.append(f"- Enrollee: {claim.get('enrollee_id', 'N/A')}")
        report.append(f"- Facility: {claim.get('facility_name') or claim.get('facility_code', 'Unknown')}")
        report.append(f"- Date: {claim.get('claim_date', 'N/A')}")
        report.append(f"- Amount: ₦{claim.get('total_amount', 0):,.2f}")
        report.append(f"- Line Items: {claim.get('line_count', 0)}")
        report.append("")

        if result['success']:
            vetting = result['result']

            report.append(f"**Vetting Status:** {vetting['vetting_status']}")
            report.append("")

            checks = vetting.get('checks', [])
            if checks:
                report.append(f"**Checks ({len(checks)}):**")
                report.append("")

                for check in checks:
                    emoji = {"PASS": "✅", "QUERY": "⚠️", "FAIL": "❌"}.get(check['status'], "❓")
                    report.append(f"{emoji} **{check['check_name']}**: {check['status']}")
                    report.append(f"  - {check['remark_text']}")

                    if check.get('variance'):
                        report.append(f"  - Variance: {check['variance']}")

                    report.append("")

            summary = vetting.get('claim_summary', {})
            if summary:
                report.append("**Summary:**")
                report.append(f"- Submitted: ₦{summary.get('total_submitted_amount', 0):,.2f}")
                report.append(f"- Recommended: ₦{summary.get('total_recommended_amount', 0):,.2f}")
                report.append("")

        else:
            report.append(f"**Error:** {result['error']}")
            report.append("")

        report.append("---")
        report.append("")

    return "\n".join(report)


async def main():
    """Main execution."""
    print("╔═══════════════════════════════════════════════════════════════╗")
    print("║  HIVA AI Vetting — Direct Database Test                      ║")
    print("╚═══════════════════════════════════════════════════════════════╝")
    print("")

    # Connect to HIP database
    connection = await get_hip_connection()
    if not connection:
        print("\n❌ Cannot proceed without database connection")
        return

    try:
        # Fetch sample claims
        claims = await fetch_sample_claims(connection)

        if not claims:
            print("\n❌ No claims found in database")
            return

        print(f"\n✅ Found {len(claims)} claims")
        print_claim_summary(claims)

        # Test vetting for each claim
        print("\n" + "="*80)
        print("🚀 RUNNING VETTING TESTS")
        print("="*80)

        results = []
        for i, claim in enumerate(claims, 1):
            print(f"\n[{i}/{len(claims)}]", end=" ")
            result = await test_vetting_direct(claim['claim_id'], connection)
            results.append(result)
            await asyncio.sleep(0.2)

        # Generate report
        print("\n" + "="*80)
        print("📄 GENERATING REPORT")
        print("="*80)

        report = generate_markdown_report(claims, results)

        report_path = "/opt/hiva/VETTING_LIVE_TEST_REPORT.md"
        with open(report_path, 'w') as f:
            f.write(report)

        print(f"\n✅ Report saved to {report_path}")

        # Summary
        successful = sum(1 for r in results if r['success'])
        print(f"\n📊 Final: {successful}/{len(results)} successful")

    finally:
        connection.close()
        print("\n🔌 Database connection closed")


if __name__ == "__main__":
    asyncio.run(main())
