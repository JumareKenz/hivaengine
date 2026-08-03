#!/bin/bash
# Test vetting endpoint in production with agency-aware changes

echo "Testing vetting service with claim from Kogi (agency 90)..."
echo

python3 << 'EOF'
import asyncio
import sys
from decimal import Decimal

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.engine import VettingEngine
from uuid import uuid4


async def test():
    pool = await get_hip_pool()

    # Get a Kogi claim (agency 90)
    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        async with conn.cursor() as cursor:
            await cursor.execute("""
                SELECT c.id, c.agency_id
                FROM claims c
                INNER JOIN claims_services cs ON c.id = cs.claims_id
                WHERE c.agency_id = 90
                  AND cs.drugs_id IS NOT NULL
                GROUP BY c.id
                HAVING COUNT(cs.id) >= 3
                LIMIT 1
            """)

            row = await cursor.fetchone()
            if not row:
                print("No test claim found")
                return

            claim_id, agency_id = row
            print(f"Test Claim: {claim_id} (agency {agency_id})")
            print()

    # Run vetting
    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        engine = VettingEngine()

        result = await engine.vet_claim(
            claim_id=str(claim_id),
            org_id=uuid4(),
            connection=conn,
            options={
                "checks": ["price", "dosage"],
                "include_ai_recommendation": False,
            },
        )

        print(f"✅ Vetting Status: {result['vetting_status']}")
        print(f"⏱️  Duration: {result['metadata']['duration_ms']}ms")
        print(f"🔍 Checks Run: {len(result['checks'])}")
        print()

        # Show breakdown
        pass_count = sum(1 for c in result['checks'] if c['status'] == 'PASS')
        query_count = sum(1 for c in result['checks'] if c['status'] == 'QUERY')
        fail_count = sum(1 for c in result['checks'] if c['status'] == 'FAIL')

        print(f"   PASS:  {pass_count}")
        print(f"   QUERY: {query_count}")
        print(f"   FAIL:  {fail_count}")
        print()

        print("Sample checks:")
        for check in result['checks'][:3]:
            print(f"   [{check['status']}] {check['check_name']}")
            print(f"      {check['reason'][:70]}...")
            print()

asyncio.run(test())
EOF
