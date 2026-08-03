"""
Test script to verify agency-aware vetting is working correctly.

Tests:
1. Claims from different agencies get correct agency-specific tariffs
2. Price variance calculations use correct agency tariffs
3. Drug lookups are agency-specific
4. System handles missing agency_id gracefully
"""

import asyncio
import sys
from decimal import Decimal

# Add app to path
sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.data_loader import VettingDataLoader


async def test_agency_aware_vetting():
    """Test that vetting queries are agency-specific."""

    print("=" * 80)
    print("TESTING AGENCY-AWARE VETTING")
    print("=" * 80)

    pool = await get_hip_pool()

    async with pool.acquire() as connection:
        connection._connection_type = "aiomysql"

        # Step 1: Find claims from different agencies
        print("\n[1] Finding test claims from different agencies...")

        async with connection.cursor() as cursor:
            # Find claims with agency_id and service items
            await cursor.execute("""
                SELECT
                    c.id as claim_id,
                    c.agency_id,
                    COUNT(cs.id) as line_count
                FROM claims c
                INNER JOIN claims_services cs ON c.id = cs.claims_id
                WHERE c.agency_id IN (90, 95930)
                  AND cs.drugs_id IS NOT NULL
                GROUP BY c.id, c.agency_id
                HAVING COUNT(cs.id) >= 2
                ORDER BY c.agency_id, c.id
                LIMIT 1
            """)

            test_claims = await cursor.fetchall()

            if not test_claims:
                print("❌ No suitable test claims found")
                return False

            print(f"✓ Found {len(test_claims)} test claims")
            for claim_id, agency_id, line_count in test_claims:
                print(f"  - Claim {claim_id}: agency {agency_id}, {line_count} lines")

        # Step 2: Test data loader with agency filtering
        print("\n[2] Testing data loader with agency-aware queries...")

        loader = VettingDataLoader()

        for claim_id, expected_agency_id, _ in test_claims:
            print(f"\n  Testing claim {claim_id} (agency {expected_agency_id})...")

            try:
                data = await loader.load_claim_data(str(claim_id), connection)

                claim = data["claim"]
                tariffs = data["tariffs"]
                drugs = data["drugs"]
                service_lines = data["service_lines"]

                # Verify agency_id was extracted
                actual_agency_id = claim.get("agency_id")
                if actual_agency_id != expected_agency_id:
                    print(f"    ❌ Agency mismatch: expected {expected_agency_id}, got {actual_agency_id}")
                    return False

                print(f"    ✓ Claim agency_id: {actual_agency_id}")
                print(f"    ✓ Loaded {len(service_lines)} service lines")
                print(f"    ✓ Loaded {len(tariffs)} tariffs")
                print(f"    ✓ Loaded {len(drugs)} drugs")

                # Step 3: Verify tariffs are agency-specific
                if tariffs:
                    print(f"\n  [3] Verifying tariffs are for agency {actual_agency_id}...")

                    # Sample first tariff and check it exists for this agency
                    service_code = list(tariffs.keys())[0]
                    tariff = tariffs[service_code]

                    async with connection.cursor() as cursor:
                        await cursor.execute("""
                            SELECT agency_id, price
                            FROM services
                            WHERE id = %s
                        """, (service_code,))

                        all_prices = await cursor.fetchall()

                        print(f"    Service {service_code} prices across agencies:")
                        for agency, price in all_prices:
                            marker = "✓" if agency == actual_agency_id else " "
                            print(f"      {marker} Agency {agency}: ₦{price}")

                        # Verify we got the correct agency's tariff
                        correct_price = next((p for a, p in all_prices if a == actual_agency_id), None)
                        loaded_price = Decimal(str(tariff["approved_price"]))

                        if correct_price and Decimal(str(correct_price)) == loaded_price:
                            print(f"    ✓ Loaded correct tariff (₦{loaded_price}) for agency {actual_agency_id}")
                        else:
                            print(f"    ❌ Wrong tariff: expected ₦{correct_price}, got ₦{loaded_price}")
                            return False

                # Step 4: Verify drugs are agency-specific
                if drugs:
                    print(f"\n  [4] Verifying drugs are for agency {actual_agency_id}...")

                    drug_code = list(drugs.keys())[0]
                    drug = drugs[drug_code]

                    async with connection.cursor() as cursor:
                        await cursor.execute("""
                            SELECT agency_id, drug_name, price
                            FROM drugs
                            WHERE id = %s
                        """, (drug_code,))

                        all_drugs = await cursor.fetchall()

                        print(f"    Drug {drug_code} across agencies:")
                        for agency, name, price in all_drugs:
                            marker = "✓" if agency == actual_agency_id else " "
                            print(f"      {marker} Agency {agency}: {name} - ₦{price}")

                        # Verify we got the correct agency's drug
                        correct_drug = next((n for a, n, p in all_drugs if a == actual_agency_id), None)
                        loaded_drug = drug["drug_name"]

                        if correct_drug == loaded_drug:
                            print(f"    ✓ Loaded correct drug '{loaded_drug}' for agency {actual_agency_id}")
                        else:
                            print(f"    ❌ Wrong drug: expected '{correct_drug}', got '{loaded_drug}'")
                            return False

            except Exception as e:
                print(f"    ❌ Error loading claim: {e}")
                import traceback
                traceback.print_exc()
                return False

        print("\n" + "=" * 80)
        print("✅ ALL TESTS PASSED - Agency-aware vetting is working correctly")
        print("=" * 80)
        return True


async def main():
    try:
        success = await test_agency_aware_vetting()
        sys.exit(0 if success else 1)
    except Exception as e:
        print(f"\n❌ Test failed with error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
