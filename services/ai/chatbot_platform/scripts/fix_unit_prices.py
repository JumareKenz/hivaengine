"""
Fix Phase 5 Unit Price Calculation

The original Phase 5 script incorrectly calculated percentiles using linear
interpolation between MIN and MAX. This resulted in incorrect P75/P90 values
(e.g., Paracetamol showing ₦8,434 instead of ₦150).

This script recalculates unit price percentiles correctly using proper SQL
percentile logic.
"""

import asyncio
import aiomysql
import os
from decimal import Decimal


async def fix_unit_prices():
    # Load environment
    with open('.env') as f:
        for line in f:
            if '=' in line and not line.startswith('#'):
                key, val = line.strip().split('=', 1)
                os.environ[key] = val

    print("="*80)
    print("FIXING PHASE 5 UNIT PRICE PERCENTILES")
    print("="*80)

    conn = await aiomysql.connect(
        host=os.getenv("HIP_DB_HOST"),
        port=int(os.getenv("HIP_DB_PORT", "3306")),
        user=os.getenv("HIP_DB_USER"),
        password=os.getenv("HIP_DB_PASSWORD"),
        db=os.getenv("HIP_DB_NAME"),
    )

    try:
        async with conn.cursor() as cursor:
            # Get all drug-agency combinations
            await cursor.execute("""
                SELECT drug_id, agency_id, drug_name
                FROM drug_vetting_stats
                ORDER BY agency_id, drug_id
            """)
            stats = await cursor.fetchall()

            print(f"\n[1] Found {len(stats)} drug-agency combinations")
            print(f"\n[2] Recalculating unit price percentiles...")

            updated_count = 0
            skipped_count = 0

            for drug_id, agency_id, drug_name in stats:
                # Get all vetted unit prices for this drug
                # Only use claims where vetted_price was set (vetting happened)
                await cursor.execute("""
                    SELECT
                        cs.vetted_price / NULLIF(cs.dose * cs.frequency * cs.days, 0) as vetted_unit_price
                    FROM claims_services cs
                    INNER JOIN claims c ON cs.claims_id = c.id
                    WHERE c.agency_id = %s
                      AND cs.drugs_id = %s
                      AND cs.cost IS NOT NULL
                      AND cs.cost > 0
                      AND cs.dose IS NOT NULL
                      AND cs.frequency IS NOT NULL
                      AND cs.days IS NOT NULL
                      AND cs.dose > 0
                      AND cs.frequency > 0
                      AND cs.days > 0
                      AND cs.vetted_price IS NOT NULL
                      AND cs.vetted_price > 0
                    ORDER BY vetted_unit_price
                """, (agency_id, drug_id))

                unit_prices = [row[0] for row in await cursor.fetchall() if row[0] is not None]

                if not unit_prices:
                    skipped_count += 1
                    continue

                # Calculate proper percentiles
                count = len(unit_prices)

                # Calculate indices
                p25_idx = int(count * 0.25)
                p50_idx = int(count * 0.50)
                p75_idx = int(count * 0.75)
                p90_idx = int(count * 0.90)

                # Get percentile values
                avg_unit = sum(unit_prices) / count
                p25_unit = unit_prices[p25_idx]
                p50_unit = unit_prices[p50_idx]
                p75_unit = unit_prices[p75_idx]
                p90_unit = unit_prices[p90_idx]
                min_unit = unit_prices[0]
                max_unit = unit_prices[-1]

                # Also calculate claimed unit prices
                await cursor.execute("""
                    SELECT
                        AVG(cs.cost / NULLIF(cs.dose * cs.frequency * cs.days, 0)) as avg_claimed_unit
                    FROM claims_services cs
                    INNER JOIN claims c ON cs.claims_id = c.id
                    WHERE c.agency_id = %s
                      AND cs.drugs_id = %s
                      AND cs.cost IS NOT NULL
                      AND cs.cost > 0
                      AND cs.dose IS NOT NULL
                      AND cs.frequency IS NOT NULL
                      AND cs.days IS NOT NULL
                      AND cs.dose > 0
                      AND cs.frequency > 0
                      AND cs.days > 0
                """, (agency_id, drug_id))

                row = await cursor.fetchone()
                avg_claimed_unit = row[0] if row and row[0] else avg_unit

                # Update database
                await cursor.execute("""
                    UPDATE drug_vetting_stats
                    SET
                        avg_claimed_unit_price = %s,
                        avg_vetted_unit_price = %s,
                        p25_vetted_unit_price = %s,
                        p50_vetted_unit_price = %s,
                        p75_vetted_unit_price = %s,
                        p90_vetted_unit_price = %s,
                        min_vetted_unit_price = %s,
                        max_vetted_unit_price = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE agency_id = %s AND drug_id = %s
                """, (
                    avg_claimed_unit, avg_unit,
                    p25_unit, p50_unit, p75_unit, p90_unit,
                    min_unit, max_unit,
                    agency_id, drug_id
                ))

                updated_count += 1

                # Show progress every 50 drugs
                if updated_count % 50 == 0:
                    await conn.commit()
                    print(f"   Processed {updated_count}/{len(stats)} drugs...")

            # Final commit
            await conn.commit()

            print(f"\n[3] Update complete!")
            print(f"   ✓ Updated: {updated_count} drugs")
            print(f"   ⊘ Skipped: {skipped_count} drugs (no data)")

            # Verify with Paracetamol
            print(f"\n{'='*80}")
            print("VERIFICATION: Paracetamol (Drug 3558, Agency 90)")
            print(f"{'='*80}")

            await cursor.execute("""
                SELECT
                    drug_name,
                    tariff_price,
                    avg_claimed_unit_price,
                    avg_vetted_unit_price,
                    p75_vetted_unit_price,
                    p90_vetted_unit_price,
                    total_claims
                FROM drug_vetting_stats
                WHERE drug_id = 3558 AND agency_id = 90
            """)

            row = await cursor.fetchone()
            if row:
                print(f"Drug:        {row[0]}")
                print(f"Tariff:      ₦{float(row[1]):.2f}")
                print(f"Avg Claimed: ₦{float(row[2]):.2f}")
                print(f"Avg Vetted:  ₦{float(row[3]):.2f}")
                print(f"P75 Vetted:  ₦{float(row[4]):.2f}")
                print(f"P90 Vetted:  ₦{float(row[5]):.2f}")
                print(f"Total Claims: {row[6]}")

                # Calculate thresholds
                tariff = float(row[1])
                p75 = float(row[4])
                p90 = float(row[5])

                query_th = p75 / tariff * 1.25
                fail_th = p90 / tariff * 1.5

                print(f"\nCalculated Thresholds:")
                print(f"  Query: {query_th:.2f}x tariff")
                print(f"  Fail:  {fail_th:.2f}x tariff")

    finally:
        conn.close()

    print(f"\n{'='*80}")
    print("FIX COMPLETE")
    print(f"{'='*80}\n")


if __name__ == "__main__":
    asyncio.run(fix_unit_prices())
