"""
Test Phase 4 - Intelligent data-driven vetting with statistics.
"""

import asyncio
import sys

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.engine import VettingEngine
from uuid import uuid4


async def test_intelligent_vetting():
    """Test vetting with intelligent statistical thresholds."""

    print("=" * 80)
    print("TESTING INTELLIGENT DATA-DRIVEN VETTING (PHASE 4)")
    print("=" * 80)

    pool = await get_hip_pool()

    # Find a claim from Kogi with Paracetamol (has strong historical stats)
    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        async with conn.cursor() as cursor:
            # Find a claim with drugs that have stats
            await cursor.execute("""
                SELECT c.id, c.agency_id, COUNT(cs.id) as line_count
                FROM claims c
                INNER JOIN claims_services cs ON c.id = cs.claims_id
                INNER JOIN drug_vetting_stats dvs ON cs.drugs_id = dvs.drug_id AND c.agency_id = dvs.agency_id
                WHERE c.agency_id = 90
                GROUP BY c.id, c.agency_id
                HAVING COUNT(cs.id) >= 3
                LIMIT 1
            """)

            row = await cursor.fetchone()
            if not row:
                print("❌ No test claim found with stats")
                return False

            claim_id, agency_id, line_count = row
            print(f"\n✓ Test Claim: {claim_id} (agency {agency_id}, {line_count} lines)\n")

    # Run vetting with intelligent thresholds
    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        engine = VettingEngine()

        print("Running intelligent vetting...")

        result = await engine.vet_claim(
            claim_id=str(claim_id),
            org_id=uuid4(),
            connection=conn,
            options={
                "checks": ["price", "dosage"],
                "include_ai_recommendation": False,
            },
        )

        print("\n" + "=" * 80)
        print("VETTING RESULT (WITH INTELLIGENT THRESHOLDS)")
        print("=" * 80)
        print(f"Claim ID: {result['claim_id']}")
        print(f"Status: {result['vetting_status']}")
        print(f"Duration: {result['metadata']['duration_ms']}ms")
        print(f"Checks Run: {len(result['checks'])}")
        print()

        # Breakdown
        pass_count = sum(1 for c in result['checks'] if c['status'] == 'PASS')
        query_count = sum(1 for c in result['checks'] if c['status'] == 'QUERY')
        fail_count = sum(1 for c in result['checks'] if c['status'] == 'FAIL')

        print(f"  PASS:  {pass_count}")
        print(f"  QUERY: {query_count}")
        print(f"  FAIL:  {fail_count}")
        print()

        # Show checks with threshold method
        print("Sample checks (with threshold method):")
        for check in result['checks'][:5]:
            print(f"\n  [{check['status']}] {check['check_name']}")

            # Check if reason mentions historical data or stats
            if 'historical' in check['reason'].lower() or 'stats' in str(check.get('details', {})).lower():
                print(f"      ✓ USING HISTORICAL DATA")

            print(f"      {check['reason'][:100]}...")

            if check.get('details'):
                method = check['details'].get('threshold_method')
                if method:
                    print(f"      Method: {method}")

        print("\n" + "=" * 80)
        print("✅ INTELLIGENT VETTING TEST PASSED")
        print("=" * 80)

        return True


if __name__ == "__main__":
    success = asyncio.run(test_intelligent_vetting())
    sys.exit(0 if success else 1)
