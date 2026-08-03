"""
Test to verify statistics are being used in vetting logic.
"""

import asyncio
import sys

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.data_loader import VettingDataLoader
from app.services.vetting.checks.price import check_price_variance
from app.services.vetting.checks.dosage import check_dosage_validity


async def test_stats_usage():
    """Test that stats are loaded and used in vetting checks."""

    print("=" * 80)
    print("VERIFYING STATISTICS USAGE IN VETTING LOGIC")
    print("=" * 80)

    pool = await get_hip_pool()

    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        # Load data for a claim
        loader = VettingDataLoader()
        data = await loader.load_claim_data("3819", conn)

        print(f"\n[1] Data Loaded:")
        print(f"   Claim: {data['claim'].get('claim_id')}")
        print(f"   Agency: {data['claim'].get('agency_id')}")
        print(f"   Service Lines: {len(data['service_lines'])}")
        print(f"   Drugs: {len(data['drugs'])}")
        print(f"   Drug Stats: {len(data.get('drug_stats', {}))}")

        drug_stats = data.get('drug_stats', {})

        if drug_stats:
            print(f"\n[2] Statistics Available:")
            for drug_id, stats in list(drug_stats.items())[:3]:
                print(f"\n   Drug {drug_id}: {stats.get('drug_name')}")
                print(f"      Tariff: ₦{stats.get('tariff_price')}")
                print(f"      Avg Vetted: ₦{stats.get('avg_vetted_price')}")
                print(f"      P75: ₦{stats.get('p75_vetted_price')}")
                print(f"      P90: ₦{stats.get('p90_vetted_price')}")
                print(f"      Max Days: {stats.get('max_vetted_days')}")
                print(f"      Total Claims: {stats.get('total_claims')}")
        else:
            print(f"\n[2] ⚠️  No drug stats loaded")

        # Test price check with stats
        print(f"\n[3] Running Price Check with Stats:")
        price_results = check_price_variance(
            data['service_lines'],
            data['tariffs'],
            tolerance_pct=15.0,
            drug_stats=drug_stats
        )

        print(f"   Price checks: {len(price_results)}")

        # Test dosage check with stats
        print(f"\n[4] Running Dosage Check with Stats:")
        dosage_results = check_dosage_validity(
            data['service_lines'],
            data['drugs'],
            drug_stats=drug_stats
        )

        print(f"   Dosage checks: {len(dosage_results)}")

        # Show sample results
        print(f"\n[5] Sample Check Results:")
        all_results = price_results + dosage_results

        for i, result in enumerate(all_results[:5], 1):
            print(f"\n   Check {i}: {result.check_name} - {result.status.value}")
            print(f"      {result.reason[:80]}...")

            # Check if historical data was used
            details = result.to_dict().get('details', {})
            if 'threshold_method' in details:
                print(f"      ✓ Threshold Method: {details['threshold_method']}")

        print(f"\n" + "=" * 80)

        if drug_stats:
            print("✅ STATISTICS ARE LOADED AND AVAILABLE FOR VETTING")
        else:
            print("⚠️  WARNING: Statistics not loaded (may need to rebuild stats table)")

        print("=" * 80)


if __name__ == "__main__":
    asyncio.run(test_stats_usage())
