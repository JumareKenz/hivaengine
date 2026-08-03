"""
Phase 5 Enhancements: Unit Price Normalization + Provider Risk Scoring

Creates enhanced statistics with unit price normalization and provider risk profiles.
"""

import asyncio
import sys
from decimal import Decimal

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool


async def build_phase5():
    """Build Phase 5 enhancements."""

    print("=" * 80)
    print("PHASE 5: UNIT PRICE NORMALIZATION + PROVIDER RISK SCORING")
    print("=" * 80)

    pool = await get_hip_pool()

    async with pool.acquire() as conn:
        conn._connection_type = "aiomysql"

        # =====================================================================
        # PART 1: UPDATE DRUG STATS WITH UNIT PRICE NORMALIZATION
        # =====================================================================

        print("\n[1] Adding unit price columns to drug_vetting_stats...")

        async with conn.cursor() as cursor:
            # Add unit price columns (one at a time to handle if exists)
            columns_to_add = [
                "avg_claimed_unit_price",
                "avg_vetted_unit_price",
                "p25_vetted_unit_price",
                "p50_vetted_unit_price",
                "p75_vetted_unit_price",
                "p90_vetted_unit_price",
                "min_vetted_unit_price",
                "max_vetted_unit_price"
            ]

            for col in columns_to_add:
                try:
                    await cursor.execute(f"""
                        ALTER TABLE drug_vetting_stats
                        ADD COLUMN {col} DECIMAL(10,2)
                    """)
                except Exception as e:
                    # Column already exists, ignore
                    if "Duplicate column" not in str(e):
                        raise

            print("   ✓ Unit price columns added")

        print("\n[2] Computing unit price statistics per drug...")

        async with conn.cursor() as cursor:
            # Get agencies with data
            await cursor.execute("""
                SELECT DISTINCT agency_id
                FROM drug_vetting_stats
                ORDER BY agency_id
            """)

            agencies = [row[0] for row in await cursor.fetchall()]
            print(f"   Processing {len(agencies)} agencies...")

            for agency_id in agencies:
                print(f"\n   Agency {agency_id}:")

                # Get drugs for this agency
                await cursor.execute("""
                    SELECT drug_id
                    FROM drug_vetting_stats
                    WHERE agency_id = %s
                """, (agency_id,))

                drug_ids = [row[0] for row in await cursor.fetchall()]
                print(f"      {len(drug_ids)} drugs to process")

                for drug_id in drug_ids:
                    # Calculate unit price statistics
                    await cursor.execute("""
                        SELECT
                            -- Claimed unit prices
                            AVG(cs.cost / NULLIF(cs.dose * cs.frequency * cs.days, 0)) as avg_claimed_unit,

                            -- Vetted unit prices
                            AVG(cs.vetted_price / NULLIF(cs.dose * cs.frequency * cs.days, 0)) as avg_vetted_unit,
                            MIN(cs.vetted_price / NULLIF(cs.dose * cs.frequency * cs.days, 0)) as min_vetted_unit,
                            MAX(cs.vetted_price / NULLIF(cs.dose * cs.frequency * cs.days, 0)) as max_vetted_unit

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
                    """, (agency_id, drug_id))

                    row = await cursor.fetchone()
                    if not row or row[0] is None:
                        continue

                    (avg_claimed_unit, avg_vetted_unit, min_vetted_unit, max_vetted_unit) = row

                    # Calculate percentiles (approximation)
                    p25 = float(min_vetted_unit) + (float(max_vetted_unit) - float(min_vetted_unit)) * 0.25 if max_vetted_unit else None
                    p50 = float(min_vetted_unit) + (float(max_vetted_unit) - float(min_vetted_unit)) * 0.50 if max_vetted_unit else None
                    p75 = float(min_vetted_unit) + (float(max_vetted_unit) - float(min_vetted_unit)) * 0.75 if max_vetted_unit else None
                    p90 = float(min_vetted_unit) + (float(max_vetted_unit) - float(min_vetted_unit)) * 0.90 if max_vetted_unit else None

                    # Update stats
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
                        avg_claimed_unit, avg_vetted_unit,
                        p25, p50, p75, p90,
                        min_vetted_unit, max_vetted_unit,
                        agency_id, drug_id
                    ))

                await conn.commit()
                print(f"      ✓ Updated {len(drug_ids)} drugs")

        # =====================================================================
        # PART 2: CREATE PROVIDER RISK SCORES TABLE
        # =====================================================================

        print("\n[3] Creating provider_risk_scores table...")

        async with conn.cursor() as cursor:
            await cursor.execute("""
                CREATE TABLE IF NOT EXISTS provider_risk_scores (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    provider_id INT NOT NULL,
                    agency_id INT NOT NULL,

                    -- Volume metrics
                    total_claims INT DEFAULT 0,
                    total_line_items INT DEFAULT 0,

                    -- Adjustment metrics
                    total_adjusted_items INT DEFAULT 0,
                    adjustment_rate DECIMAL(5,2) DEFAULT 0.00,
                    avg_price_reduction_pct DECIMAL(5,2) DEFAULT 0.00,

                    -- Rejection metrics
                    total_rejected_items INT DEFAULT 0,
                    rejection_rate DECIMAL(5,2) DEFAULT 0.00,

                    -- Financial metrics
                    total_claimed_amount DECIMAL(15,2) DEFAULT 0.00,
                    total_vetted_amount DECIMAL(15,2) DEFAULT 0.00,
                    total_reduction_amount DECIMAL(15,2) DEFAULT 0.00,

                    -- Risk classification
                    risk_score DECIMAL(5,2) DEFAULT 0.00,
                    risk_level ENUM('LOW', 'MEDIUM', 'HIGH', 'CRITICAL') DEFAULT 'LOW',

                    -- Flags
                    frequent_overcharger BOOLEAN DEFAULT FALSE,
                    suspicious_patterns BOOLEAN DEFAULT FALSE,

                    -- Metadata
                    claims_analyzed INT DEFAULT 0,
                    last_claim_date DATE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

                    UNIQUE KEY unique_provider_agency (provider_id, agency_id),
                    KEY idx_provider (provider_id),
                    KEY idx_agency (agency_id),
                    KEY idx_risk_level (risk_level),
                    KEY idx_risk_score (risk_score)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """)

            print("   ✓ Table created/verified")

        print("\n[4] Computing provider risk scores...")

        async with conn.cursor() as cursor:
            # Get agencies
            await cursor.execute("""
                SELECT DISTINCT agency_id
                FROM claims
                WHERE agency_id IS NOT NULL
            """)

            agencies = [row[0] for row in await cursor.fetchall()]

            for agency_id in agencies:
                print(f"\n   Agency {agency_id}:")

                # Get providers with significant volume
                await cursor.execute("""
                    SELECT
                        c.provider_id,
                        COUNT(DISTINCT c.id) as claim_count,
                        COUNT(cs.id) as line_count,
                        MAX(c.created_at) as last_claim_date
                    FROM claims c
                    INNER JOIN claims_services cs ON c.id = cs.claims_id
                    WHERE c.agency_id = %s
                      AND c.provider_id IS NOT NULL
                    GROUP BY c.provider_id
                    HAVING COUNT(DISTINCT c.id) >= 10
                    ORDER BY COUNT(DISTINCT c.id) DESC
                """, (agency_id,))

                providers = await cursor.fetchall()
                print(f"      {len(providers)} providers with ≥10 claims")

                for provider_id, claim_count, line_count, last_claim_date in providers:
                    # Calculate detailed metrics
                    await cursor.execute("""
                        SELECT
                            COUNT(DISTINCT c.id) as total_claims,
                            COUNT(cs.id) as total_items,

                            -- Adjustments
                            SUM(CASE WHEN cs.vetted_price IS NOT NULL AND cs.vetted_price != cs.cost THEN 1 ELSE 0 END) as adjusted_items,

                            -- Rejections (vetted to 0)
                            SUM(CASE WHEN cs.vetted_price = 0 THEN 1 ELSE 0 END) as rejected_items,

                            -- Financial
                            SUM(cs.cost) as total_claimed,
                            SUM(IFNULL(cs.vetted_price, cs.cost)) as total_vetted,
                            SUM(cs.cost - IFNULL(cs.vetted_price, cs.cost)) as total_reduction

                        FROM claims c
                        INNER JOIN claims_services cs ON c.id = cs.claims_id
                        WHERE c.agency_id = %s
                          AND c.provider_id = %s
                          AND cs.cost IS NOT NULL
                          AND cs.cost > 0
                    """, (agency_id, provider_id))

                    row = await cursor.fetchone()
                    if not row:
                        continue

                    (total_claims, total_items, adjusted_items, rejected_items,
                     total_claimed, total_vetted, total_reduction) = row

                    # Calculate rates
                    adjustment_rate = (adjusted_items / total_items * 100) if total_items else 0
                    rejection_rate = (rejected_items / total_items * 100) if total_items else 0
                    avg_reduction_pct = (total_reduction / total_claimed * 100) if total_claimed else 0

                    # Calculate risk score (0-100)
                    risk_score = (
                        float(adjustment_rate) * 0.4 +  # 40% weight on adjustment rate
                        float(rejection_rate) * 0.3 +    # 30% weight on rejection rate
                        min(float(avg_reduction_pct), 100) * 0.3  # 30% weight on reduction %
                    )

                    # Classify risk level
                    if risk_score >= 75:
                        risk_level = 'CRITICAL'
                        frequent_overcharger = True
                    elif risk_score >= 50:
                        risk_level = 'HIGH'
                        frequent_overcharger = True
                    elif risk_score >= 30:
                        risk_level = 'MEDIUM'
                        frequent_overcharger = False
                    else:
                        risk_level = 'LOW'
                        frequent_overcharger = False

                    # Detect suspicious patterns
                    suspicious = (
                        rejection_rate > 20 or  # >20% items rejected
                        avg_reduction_pct > 50  # >50% average reduction
                    )

                    # Insert or update
                    await cursor.execute("""
                        INSERT INTO provider_risk_scores (
                            provider_id, agency_id,
                            total_claims, total_line_items,
                            total_adjusted_items, adjustment_rate, avg_price_reduction_pct,
                            total_rejected_items, rejection_rate,
                            total_claimed_amount, total_vetted_amount, total_reduction_amount,
                            risk_score, risk_level,
                            frequent_overcharger, suspicious_patterns,
                            claims_analyzed, last_claim_date
                        ) VALUES (
                            %s, %s,
                            %s, %s,
                            %s, %s, %s,
                            %s, %s,
                            %s, %s, %s,
                            %s, %s,
                            %s, %s,
                            %s, %s
                        )
                        ON DUPLICATE KEY UPDATE
                            total_claims = VALUES(total_claims),
                            total_line_items = VALUES(total_line_items),
                            total_adjusted_items = VALUES(total_adjusted_items),
                            adjustment_rate = VALUES(adjustment_rate),
                            avg_price_reduction_pct = VALUES(avg_price_reduction_pct),
                            total_rejected_items = VALUES(total_rejected_items),
                            rejection_rate = VALUES(rejection_rate),
                            total_claimed_amount = VALUES(total_claimed_amount),
                            total_vetted_amount = VALUES(total_vetted_amount),
                            total_reduction_amount = VALUES(total_reduction_amount),
                            risk_score = VALUES(risk_score),
                            risk_level = VALUES(risk_level),
                            frequent_overcharger = VALUES(frequent_overcharger),
                            suspicious_patterns = VALUES(suspicious_patterns),
                            claims_analyzed = VALUES(claims_analyzed),
                            last_claim_date = VALUES(last_claim_date),
                            updated_at = CURRENT_TIMESTAMP
                    """, (
                        provider_id, agency_id,
                        total_claims, total_items,
                        adjusted_items, adjustment_rate, avg_reduction_pct,
                        rejected_items, rejection_rate,
                        total_claimed, total_vetted, total_reduction,
                        risk_score, risk_level,
                        frequent_overcharger, suspicious,
                        total_claims, last_claim_date
                    ))

                await conn.commit()
                print(f"      ✓ Scored {len(providers)} providers")

        # =====================================================================
        # SHOW RESULTS
        # =====================================================================

        print("\n[5] Sample Results:\n")

        print("=" * 80)
        print("UNIT PRICE STATISTICS (Top 5 drugs)")
        print("=" * 80)

        async with conn.cursor() as cursor:
            await cursor.execute("""
                SELECT
                    agency_id,
                    drug_name,
                    tariff_price,
                    avg_claimed_unit_price,
                    avg_vetted_unit_price,
                    p50_vetted_unit_price,
                    p75_vetted_unit_price,
                    p90_vetted_unit_price,
                    total_claims
                FROM drug_vetting_stats
                WHERE avg_vetted_unit_price IS NOT NULL
                ORDER BY total_claims DESC
                LIMIT 5
            """)

            rows = await cursor.fetchall()

            print(f"\n{'Agency':<8} {'Drug':<20} {'Tariff':<10} {'Avg Claimed':<12} {'Avg Vetted':<12} {'P50':<10} {'P75':<10} {'P90':<10} {'Claims':<8}")
            print("-" * 120)

            for row in rows:
                print(f"{row[0]:<8} {row[1][:19]:<20} ₦{float(row[2]) if row[2] else 0:<9.2f} "
                      f"₦{float(row[3]) if row[3] else 0:<11.2f} ₦{float(row[4]) if row[4] else 0:<11.2f} "
                      f"₦{float(row[5]) if row[5] else 0:<9.2f} ₦{float(row[6]) if row[6] else 0:<9.2f} "
                      f"₦{float(row[7]) if row[7] else 0:<9.2f} {row[8]:<8}")

        print("\n" + "=" * 80)
        print("PROVIDER RISK SCORES (High Risk Providers)")
        print("=" * 80)

        async with conn.cursor() as cursor:
            await cursor.execute("""
                SELECT
                    provider_id,
                    agency_id,
                    total_claims,
                    adjustment_rate,
                    rejection_rate,
                    avg_price_reduction_pct,
                    risk_score,
                    risk_level,
                    frequent_overcharger,
                    suspicious_patterns
                FROM provider_risk_scores
                WHERE risk_level IN ('HIGH', 'CRITICAL')
                ORDER BY risk_score DESC
                LIMIT 10
            """)

            rows = await cursor.fetchall()

            print(f"\n{'Provider':<10} {'Agency':<8} {'Claims':<8} {'Adj%':<8} {'Rej%':<8} {'Reduction%':<12} {'Risk':<8} {'Level':<10} {'Overcharger':<12} {'Suspicious':<12}")
            print("-" * 120)

            for row in rows:
                print(f"{row[0]:<10} {row[1]:<8} {row[2]:<8} {float(row[3]):<7.1f}% {float(row[4]):<7.1f}% "
                      f"{float(row[5]):<11.1f}% {float(row[6]):<7.1f} {row[7]:<10} {'Yes' if row[8] else 'No':<12} {'Yes' if row[9] else 'No':<12}")

        # Summary
        async with conn.cursor() as cursor:
            await cursor.execute("""
                SELECT
                    COUNT(*) as total_providers,
                    SUM(CASE WHEN risk_level = 'LOW' THEN 1 ELSE 0 END) as low_risk,
                    SUM(CASE WHEN risk_level = 'MEDIUM' THEN 1 ELSE 0 END) as medium_risk,
                    SUM(CASE WHEN risk_level = 'HIGH' THEN 1 ELSE 0 END) as high_risk,
                    SUM(CASE WHEN risk_level = 'CRITICAL' THEN 1 ELSE 0 END) as critical_risk,
                    SUM(CASE WHEN frequent_overcharger THEN 1 ELSE 0 END) as overchargers,
                    SUM(CASE WHEN suspicious_patterns THEN 1 ELSE 0 END) as suspicious
                FROM provider_risk_scores
            """)

            row = await cursor.fetchone()

            await cursor.execute("""
                SELECT COUNT(*) FROM drug_vetting_stats WHERE avg_vetted_unit_price IS NOT NULL
            """)

            drugs_with_unit_stats = (await cursor.fetchone())[0]

            print(f"\n{'=' * 80}")
            print("✅ PHASE 5 COMPLETE")
            print(f"{'=' * 80}")
            print(f"Drug Stats Enhanced: {drugs_with_unit_stats} drugs with unit price statistics")
            print(f"Providers Scored: {row[0]} providers")
            print(f"  - Low Risk: {row[1]}")
            print(f"  - Medium Risk: {row[2]}")
            print(f"  - High Risk: {row[3]}")
            print(f"  - Critical Risk: {row[4]}")
            print(f"Frequent Overchargers: {row[5]}")
            print(f"Suspicious Patterns: {row[6]}")
            print(f"{'=' * 80}\n")


if __name__ == "__main__":
    asyncio.run(build_phase5())
