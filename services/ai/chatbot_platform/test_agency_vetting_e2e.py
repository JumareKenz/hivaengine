"""
End-to-end test of agency-aware vetting with actual claim.
"""

import asyncio
import sys

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.engine import VettingEngine
from uuid import uuid4


async def test_end_to_end():
    """Test complete vetting workflow with agency-aware pricing."""

    print("=" * 80)
    print("END-TO-END VETTING TEST (Agency-Aware)")
    print("=" * 80)

    pool = await get_hip_pool()

    # Find a test claim from Kogi (agency 90)
    async with pool.acquire() as connection:
        connection._connection_type = "aiomysql"

        async with connection.cursor() as cursor:
            # Get a claim with drugs and services
            await cursor.execute("""
                SELECT c.id, c.agency_id, COUNT(cs.id) as items
                FROM claims c
                INNER JOIN claims_services cs ON c.id = cs.claims_id
                WHERE c.agency_id = 90
                  AND cs.drugs_id IS NOT NULL
                GROUP BY c.id, c.agency_id
                HAVING COUNT(cs.id) >= 2
                LIMIT 1
            """)

            row = await cursor.fetchone()
            if not row:
                print("❌ No test claim found")
                return False

            claim_id, agency_id, item_count = row
            print(f"\n✓ Test claim: {claim_id} (agency {agency_id}, {item_count} items)\n")

    # Run vetting engine
    print("Running vetting engine...")

    async with pool.acquire() as connection:
        connection._connection_type = "aiomysql"

        engine = VettingEngine()

        try:
            result = await engine.vet_claim(
                claim_id=str(claim_id),
                org_id=uuid4(),  # Dummy org_id
                connection=connection,
                options={
                    "checks": ["price", "dosage"],
                    "include_ai_recommendation": False,
                },
            )

            print("\n" + "=" * 80)
            print("VETTING RESULT")
            print("=" * 80)
            print(f"Claim ID: {result['claim_id']}")
            print(f"Status: {result['vetting_status']}")
            print(f"Checks run: {result['metadata']['checks_run']}")
            print(f"Duration: {result['metadata']['duration_ms']}ms")
            print(f"\nChecks completed: {len(result['checks'])}")

            for check in result['checks'][:3]:  # Show first 3
                print(f"\n  - {check['check_name']}: {check['status']}")
                print(f"    {check['reason'][:100]}...")

            print("\n" + "=" * 80)
            print("✅ END-TO-END TEST PASSED")
            print("=" * 80)

            return True

        except Exception as e:
            print(f"\n❌ Vetting failed: {e}")
            import traceback
            traceback.print_exc()
            return False


if __name__ == "__main__":
    success = asyncio.run(test_end_to_end())
    sys.exit(0 if success else 1)
