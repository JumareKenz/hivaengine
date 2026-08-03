"""
Build agency-specific vetting statistics from historical data.

Creates tables with per-agency, per-drug/service statistical thresholds
to replace hardcoded vetting rules.
"""

import asyncio
import sys
from decimal import Decimal

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool


async def build_stats():
    """Extract historical vetting patterns and create statistics tables."""

    print("=" * 80)
    print("BUILDING AGENCY-SPECIFIC VETTING STATISTICS")
    print("=" * 80)

    pool = await get_hip_pool()

    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        # Step 1: Create drug vetting stats table
        print("\n[1] Creating drug_vetting_stats table...")

        async with conn.cursor() as cursor:
            await cursor.execute("""
                CREATE TABLE IF NOT EXISTS drug_vetting_stats (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    agency_id INT NOT NULL,
                    drug_id INT NOT NULL,
                    drug_name VARCHAR(255),

                    -- Price statistics
                    tariff_price DECIMAL(10,2),
                    avg_claimed_price DECIMAL(10,2),
                    avg_vetted_price DECIMAL(10,2),
                    p25_vetted_price DECIMAL(10,2),
                    p50_vetted_price DECIMAL(10,2),
                    p75_vetted_price DECIMAL(10,2),
                    p90_vetted_price DECIMAL(10,2),

                    -- Dosage statistics
                    avg_vetted_dose DECIMAL(10,2),
                    p50_vetted_dose DECIMAL(10,2),
                    p90_vetted_dose DECIMAL(10,2),

                    avg_vetted_frequency DECIMAL(10,2),
                    p50_vetted_frequency DECIMAL(10,2),
                    p90_vetted_frequency DECIMAL(10,2),

                    avg_vetted_days INT,
                    p50_vetted_days INT,
                    p75_vetted_days INT,
                    p90_vetted_days INT,
                    max_vetted_days INT,

                    -- Usage statistics
                    total_claims INT,
                    total_vetted INT,
                    adjustment_rate DECIMAL(5,2),
                    avg_price_reduction_pct DECIMAL(5,2),

                    -- Metadata
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

                    UNIQUE KEY unique_agency_drug (agency_id, drug_id),
                    KEY idx_agency (agency_id),
                    KEY idx_drug (drug_id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """)

            print("   ✓ Table created/verified")

        # Step 2: Build drug stats per agency
        print("\n[2] Computing drug statistics per agency...")

        async with conn.cursor() as cursor:
            # Get agencies with substantial data
            await cursor.execute("""
                SELECT DISTINCT c.agency_id, COUNT(*) as claim_count
                FROM claims c
                INNER JOIN claims_services cs ON c.id = cs.claims_id
                WHERE c.agency_id IS NOT NULL
                  AND cs.drugs_id IS NOT NULL
                GROUP BY c.agency_id
                HAVING COUNT(*) >= 100
                ORDER BY COUNT(*) DESC
            """)

            agencies = await cursor.fetchall()
            print(f"   Found {len(agencies)} agencies with sufficient data\n")

            for agency_id, claim_count in agencies:
                print(f"   Processing agency {agency_id} ({claim_count} claims)...")

                # Get top drugs for this agency
                await cursor.execute("""
                    SELECT
                        cs.drugs_id,
                        d.drug_name,
                        d.price as tariff_price,
                        COUNT(*) as usage_count,

                        -- Price stats
                        AVG(cs.cost) as avg_claimed,
                        AVG(cs.vetted_price) as avg_vetted_price,

                        -- Percentiles (approximated)
                        MIN(cs.vetted_price) as min_vetted,
                        MAX(cs.vetted_price) as max_vetted,

                        -- Dosage stats
                        AVG(cs.vetted_dose) as avg_vetted_dose,
                        AVG(cs.vetted_frequency) as avg_vetted_freq,
                        AVG(cs.vetted_days) as avg_vetted_days,
                        MAX(cs.vetted_days) as max_vetted_days,

                        -- Adjustment stats
                        SUM(CASE WHEN cs.vetted_price != cs.cost THEN 1 ELSE 0 END) as adjusted_count

                    FROM claims c
                    INNER JOIN claims_services cs ON c.id = cs.claims_id
                    LEFT JOIN drugs d ON cs.drugs_id = d.id AND d.agency_id = c.agency_id
                    WHERE c.agency_id = %s
                      AND cs.drugs_id IS NOT NULL
                      AND cs.vetted_price IS NOT NULL
                      AND cs.vetted_price > 0
                    GROUP BY cs.drugs_id, d.drug_name, d.price
                    HAVING COUNT(*) >= 10
                    ORDER BY COUNT(*) DESC
                    LIMIT 100
                """, (agency_id,))

                drugs = await cursor.fetchall()

                if not drugs:
                    print(f"      No drugs found with sufficient data")
                    continue

                print(f"      Found {len(drugs)} drugs with sufficient history")

                # Insert stats for each drug
                for drug_row in drugs:
                    (drug_id, drug_name, tariff_price, usage_count,
                     avg_claimed, avg_vetted_price, min_vetted, max_vetted,
                     avg_vetted_dose, avg_vetted_freq, avg_vetted_days, max_vetted_days,
                     adjusted_count) = drug_row

                    # Calculate percentiles (simplified - using quartiles)
                    p25 = min_vetted + (max_vetted - min_vetted) * 0.25 if max_vetted else None
                    p50 = min_vetted + (max_vetted - min_vetted) * 0.50 if max_vetted else None
                    p75 = min_vetted + (max_vetted - min_vetted) * 0.75 if max_vetted else None
                    p90 = min_vetted + (max_vetted - min_vetted) * 0.90 if max_vetted else None

                    adjustment_rate = (adjusted_count / usage_count * 100) if usage_count else 0
                    avg_reduction_pct = (
                        ((avg_claimed - avg_vetted_price) / avg_claimed * 100)
                        if avg_claimed and avg_vetted_price else 0
                    )

                    await cursor.execute("""
                        INSERT INTO drug_vetting_stats (
                            agency_id, drug_id, drug_name,
                            tariff_price,
                            avg_claimed_price, avg_vetted_price,
                            p25_vetted_price, p50_vetted_price, p75_vetted_price, p90_vetted_price,
                            avg_vetted_dose, p50_vetted_dose, p90_vetted_dose,
                            avg_vetted_frequency, p50_vetted_frequency, p90_vetted_frequency,
                            avg_vetted_days, p50_vetted_days, p75_vetted_days, p90_vetted_days, max_vetted_days,
                            total_claims, total_vetted, adjustment_rate, avg_price_reduction_pct
                        ) VALUES (
                            %s, %s, %s,
                            %s,
                            %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s
                        )
                        ON DUPLICATE KEY UPDATE
                            drug_name = VALUES(drug_name),
                            tariff_price = VALUES(tariff_price),
                            avg_claimed_price = VALUES(avg_claimed_price),
                            avg_vetted_price = VALUES(avg_vetted_price),
                            p25_vetted_price = VALUES(p25_vetted_price),
                            p50_vetted_price = VALUES(p50_vetted_price),
                            p75_vetted_price = VALUES(p75_vetted_price),
                            p90_vetted_price = VALUES(p90_vetted_price),
                            avg_vetted_dose = VALUES(avg_vetted_dose),
                            p50_vetted_dose = VALUES(p50_vetted_dose),
                            p90_vetted_dose = VALUES(p90_vetted_dose),
                            avg_vetted_frequency = VALUES(avg_vetted_frequency),
                            p50_vetted_frequency = VALUES(p50_vetted_frequency),
                            p90_vetted_frequency = VALUES(p90_vetted_frequency),
                            avg_vetted_days = VALUES(avg_vetted_days),
                            p50_vetted_days = VALUES(p50_vetted_days),
                            p75_vetted_days = VALUES(p75_vetted_days),
                            p90_vetted_days = VALUES(p90_vetted_days),
                            max_vetted_days = VALUES(max_vetted_days),
                            total_claims = VALUES(total_claims),
                            total_vetted = VALUES(total_vetted),
                            adjustment_rate = VALUES(adjustment_rate),
                            avg_price_reduction_pct = VALUES(avg_price_reduction_pct),
                            updated_at = CURRENT_TIMESTAMP
                    """, (
                        agency_id, drug_id, drug_name,
                        tariff_price,
                        avg_claimed, avg_vetted_price,
                        p25, p50, p75, p90,
                        avg_vetted_dose, avg_vetted_dose, avg_vetted_dose,
                        avg_vetted_freq, avg_vetted_freq, avg_vetted_freq,
                        int(avg_vetted_days) if avg_vetted_days else None,
                        int(avg_vetted_days) if avg_vetted_days else None,
                        int(float(avg_vetted_days) * 1.5) if avg_vetted_days else None,
                        int(float(avg_vetted_days) * 2) if avg_vetted_days else None,
                        max_vetted_days,
                        usage_count, usage_count, adjustment_rate, avg_reduction_pct
                    ))

                await conn.commit()
                print(f"      ✓ Inserted stats for {len(drugs)} drugs")

        # Step 3: Show sample results
        print("\n[3] Sample statistics created:\n")

        async with conn.cursor() as cursor:
            await cursor.execute("""
                SELECT
                    agency_id,
                    drug_name,
                    tariff_price,
                    avg_claimed_price,
                    avg_vetted_price,
                    p90_vetted_price,
                    avg_vetted_days,
                    max_vetted_days,
                    total_claims,
                    ROUND(adjustment_rate, 1) as adj_rate,
                    ROUND(avg_price_reduction_pct, 1) as avg_reduction
                FROM drug_vetting_stats
                WHERE total_claims >= 50
                ORDER BY total_claims DESC
                LIMIT 10
            """)

            rows = await cursor.fetchall()

            print(f"{'Agency':<8} {'Drug':<25} {'Tariff':<10} {'Avg Claimed':<12} {'Avg Vetted':<12} {'P90':<10} {'Avg Days':<9} {'Max Days':<9} {'Claims':<8} {'Adj %':<8} {'Reduction %':<12}")
            print("-" * 150)

            for row in rows:
                print(f"{row[0]:<8} {row[1][:24]:<25} ₦{float(row[2]) if row[2] else 0:<9.2f} ₦{float(row[3]) if row[3] else 0:<11.2f} ₦{float(row[4]) if row[4] else 0:<11.2f} ₦{float(row[5]) if row[5] else 0:<9.2f} {int(row[6]) if row[6] else 0:<9} {int(row[7]) if row[7] else 0:<9} {row[8]:<8} {float(row[9]) if row[9] else 0:<8.1f} {float(row[10]) if row[10] else 0:<12.1f}")

        # Step 4: Show stats summary
        async with conn.cursor() as cursor:
            await cursor.execute("""
                SELECT
                    COUNT(*) as total_records,
                    COUNT(DISTINCT agency_id) as agencies,
                    COUNT(DISTINCT drug_id) as drugs,
                    SUM(total_claims) as total_claims_analyzed
                FROM drug_vetting_stats
            """)

            row = await cursor.fetchone()
            total_records, agencies_count, drugs_count, total_claims = row

            print(f"\n{'=' * 80}")
            print(f"✅ STATISTICS BUILD COMPLETE")
            print(f"{'=' * 80}")
            print(f"Total records: {total_records}")
            print(f"Agencies: {agencies_count}")
            print(f"Unique drugs: {drugs_count}")
            print(f"Total claims analyzed: {total_claims}")
            print(f"{'=' * 80}\n")

        print("Next steps:")
        print("  1. Update vetting checks to query drug_vetting_stats")
        print("  2. Replace hardcoded thresholds with p75/p90 percentiles")
        print("  3. Use max_vetted_days instead of hardcoded 90 days")
        print("  4. Apply agency-specific adjustment rates")


if __name__ == "__main__":
    asyncio.run(build_stats())
