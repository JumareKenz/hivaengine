"""
Test Phase 5: Unit Price Normalization + Provider Risk Scoring
"""

import asyncio
import sys

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.data_loader import VettingDataLoader
from app.services.vetting.engine import VettingEngine
from uuid import uuid4


async def test_phase5():
    """Test Phase 5 enhancements."""

    print("=" * 80)
    print("TESTING PHASE 5: UNIT PRICE + PROVIDER RISK")
    print("=" * 80)

    pool = await get_hip_pool()

    # Find a high-risk provider claim
    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        async with conn.cursor() as cursor:
            # Get a claim from a high-risk provider
            await cursor.execute("""
                SELECT c.id, c.agency_id, c.provider_id, prs.risk_level, prs.risk_score
                FROM claims c
                INNER JOIN provider_risk_scores prs ON c.provider_id = prs.provider_id AND c.agency_id = prs.agency_id
                INNER JOIN claims_services cs ON c.id = cs.claims_id
                WHERE prs.risk_level IN ('HIGH', 'CRITICAL')
                  AND cs.drugs_id IS NOT NULL
                GROUP BY c.id
                HAVING COUNT(cs.id) >= 3
                LIMIT 1
            """)

            row = await cursor.fetchone()
            if not row:
                print("❌ No high-risk provider claim found, using default")
                claim_id = "3819"
                agency_id = 90
                provider_id = None
                risk_level = "UNKNOWN"
                risk_score = 0
            else:
                claim_id, agency_id, provider_id, risk_level, risk_score = row
                print(f"\n✓ High-risk claim found:")
                print(f"   Claim: {claim_id}")
                print(f"   Provider: {provider_id}")
                print(f"   Risk: {risk_level} ({risk_score:.1f})")

    print(f"\n[1] Loading data with Phase 5 enhancements...")

    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        loader = VettingDataLoader()
        data = await loader.load_claim_data(str(claim_id), conn)

        print(f"\n   Claim: {data['claim'].get('claim_id')}")
        print(f"   Agency: {data['claim'].get('agency_id')}")
        print(f"   Provider: {data['claim'].get('provider_id')}")

        drug_stats = data.get('drug_stats', {})
        provider_risk = data.get('provider_risk')

        print(f"\n[2] Drug Statistics (Phase 5 Unit Prices):")
        if drug_stats:
            for drug_id, stats in list(drug_stats.items())[:3]:
                print(f"\n   Drug {drug_id}: {stats.get('drug_name')}")
                print(f"      Tariff: ₦{stats.get('tariff_price')}")

                # Check if Phase 5 unit prices are available
                if stats.get('avg_vetted_unit_price'):
                    print(f"      ✓ UNIT PRICE STATS (Phase 5):")
                    print(f"         Avg Unit: ₦{stats.get('avg_vetted_unit_price'):.2f}")
                    print(f"         P75 Unit: ₦{stats.get('p75_vetted_unit_price'):.2f}")
                    print(f"         P90 Unit: ₦{stats.get('p90_vetted_unit_price'):.2f}")
                else:
                    print(f"      ⚠️  No unit price stats (Phase 4 only)")
        else:
            print("   No drug stats loaded")

        print(f"\n[3] Provider Risk Profile (Phase 5):")
        if provider_risk:
            print(f"   ✓ PROVIDER RISK LOADED:")
            print(f"      Risk Level: {provider_risk['risk_level']}")
            print(f"      Risk Score: {provider_risk['risk_score']:.1f}/100")
            print(f"      Total Claims: {provider_risk['total_claims']}")
            print(f"      Adjustment Rate: {provider_risk['adjustment_rate']:.1f}%")
            print(f"      Rejection Rate: {provider_risk['rejection_rate']:.1f}%")
            print(f"      Avg Reduction: {provider_risk['avg_price_reduction_pct']:.1f}%")
            print(f"      Frequent Overcharger: {'Yes' if provider_risk['frequent_overcharger'] else 'No'}")
            print(f"      Suspicious Patterns: {'Yes' if provider_risk['suspicious_patterns'] else 'No'}")
        else:
            print("   ⚠️  No provider risk data (provider not scored yet)")

    print(f"\n[4] Running vetting with Phase 5 enhancements...")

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

        print(f"\n   Status: {result['vetting_status']}")
        print(f"   Duration: {result['metadata']['duration_ms']}ms")
        print(f"   Checks: {len(result['checks'])}")

        # Check if unit price method was used
        unit_price_used = False
        for check in result['checks']:
            details = check.get('details', {})
            if details.get('threshold_method') == 'unit_price_stats':
                unit_price_used = True
                break

        if unit_price_used:
            print(f"   ✓ USING PHASE 5 UNIT PRICE THRESHOLDS")
        else:
            print(f"   ⚠️  Using Phase 4 thresholds (no unit price stats)")

    print(f"\n{'=' * 80}")
    print("✅ PHASE 5 INTEGRATION TEST COMPLETE")
    print(f"{'=' * 80}\n")


if __name__ == "__main__":
    asyncio.run(test_phase5())
