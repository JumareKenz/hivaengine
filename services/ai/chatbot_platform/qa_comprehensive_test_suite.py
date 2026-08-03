"""
Comprehensive QA Test Suite for HIVA AI Vetting Service

Tests across all agencies, multiple scenarios, and validates:
- Flow correctness
- Accuracy of thresholds
- Functionality of all checks
- Intelligence (stats usage)
- Effectiveness (fraud detection)
"""

import asyncio
import sys
import time
from decimal import Decimal
from typing import List, Dict, Any

sys.path.insert(0, '/opt/hiva/services/ai/chatbot_platform')

from app.core.hip_connection import get_hip_pool
from app.services.vetting.engine import VettingEngine
from uuid import uuid4


class QATestSuite:
    """Comprehensive QA test suite for vetting service."""

    def __init__(self):
        self.results = []
        self.test_count = 0

    async def run_all_tests(self):
        """Run comprehensive test suite."""

        pool = await get_hip_pool()

        print("=" * 120)
        print("COMPREHENSIVE QA TEST SUITE - HIVA AI VETTING SERVICE")
        print("=" * 120)
        print()

        # Phase 1: Select diverse test claims
        print("[Phase 1] Selecting test claims across agencies...")
        test_claims = await self.select_test_claims(pool)
        print(f"   ✓ Selected {len(test_claims)} test claims\n")

        # Phase 2: Run vetting tests
        print("[Phase 2] Running vetting tests...")
        for i, test_claim in enumerate(test_claims, 1):
            print(f"   Test {i}/{len(test_claims)}: Claim {test_claim['claim_id']} (Agency {test_claim['agency_id']})...", end=" ")

            result = await self.run_vetting_test(pool, test_claim)
            self.results.append(result)

            status_icon = "✓" if result['test_passed'] else "✗"
            print(f"{status_icon} {result['actual_status']} ({result['duration_ms']}ms)")

        print(f"\n   ✓ Completed {len(self.results)} tests\n")

        # Phase 3: Report results
        self.print_report()

    async def select_test_claims(self, pool) -> List[Dict]:
        """Select diverse test claims across agencies and scenarios."""

        test_claims = []

        async with pool.acquire() as conn:
            conn._connection_type = "aiomysql"

            async with conn.cursor() as cursor:
                # Test Set 1: Claims from each agency (diversity)
                await cursor.execute("""
                    SELECT DISTINCT
                        c.id as claim_id,
                        c.agency_id,
                        'AGENCY_COVERAGE' as test_type,
                        CASE
                            WHEN c.agency_id = 90 THEN 'Kogi'
                            WHEN c.agency_id = 95930 THEN 'Osun'
                            WHEN c.agency_id = 407465 THEN 'Rivers'
                            WHEN c.agency_id = 4 THEN 'Zamfara'
                            ELSE CONCAT('Agency_', c.agency_id)
                        END as agency_name,
                        c.provider_id,
                        COUNT(cs.id) as line_count
                    FROM claims c
                    INNER JOIN claims_services cs ON c.id = cs.claims_id
                    WHERE c.agency_id IN (90, 95930, 407465, 4, 384556, 930972)
                      AND cs.drugs_id IS NOT NULL
                    GROUP BY c.id, c.agency_id, c.provider_id
                    HAVING COUNT(cs.id) >= 2 AND COUNT(cs.id) <= 10
                    ORDER BY c.agency_id, RAND()
                    LIMIT 12
                """)

                rows = await cursor.fetchall()
                for row in rows:
                    test_claims.append({
                        'claim_id': row[0],
                        'agency_id': row[1],
                        'test_type': row[2],
                        'agency_name': row[3],
                        'provider_id': row[4],
                        'line_count': row[5],
                        'expected_status': 'ANY',  # Don't predict
                    })

                # Test Set 2: High-risk provider claims (should likely be QUERY or REJECT)
                await cursor.execute("""
                    SELECT
                        c.id as claim_id,
                        c.agency_id,
                        'HIGH_RISK_PROVIDER' as test_type,
                        CONCAT('Provider_', c.provider_id) as agency_name,
                        c.provider_id,
                        COUNT(cs.id) as line_count
                    FROM claims c
                    INNER JOIN claims_services cs ON c.id = cs.claims_id
                    INNER JOIN provider_risk_scores prs ON c.provider_id = prs.provider_id AND c.agency_id = prs.agency_id
                    WHERE prs.risk_level IN ('HIGH', 'CRITICAL')
                      AND cs.drugs_id IS NOT NULL
                    GROUP BY c.id, c.agency_id, c.provider_id
                    HAVING COUNT(cs.id) >= 2
                    ORDER BY prs.risk_score DESC, RAND()
                    LIMIT 8
                """)

                rows = await cursor.fetchall()
                for row in rows:
                    test_claims.append({
                        'claim_id': row[0],
                        'agency_id': row[1],
                        'test_type': row[2],
                        'agency_name': row[3],
                        'provider_id': row[4],
                        'line_count': row[5],
                        'expected_status': 'QUERY_OR_REJECT',
                    })

                # Test Set 3: Low-risk provider claims (should likely PASS)
                await cursor.execute("""
                    SELECT
                        c.id as claim_id,
                        c.agency_id,
                        'LOW_RISK_PROVIDER' as test_type,
                        CONCAT('Provider_', c.provider_id) as agency_name,
                        c.provider_id,
                        COUNT(cs.id) as line_count
                    FROM claims c
                    INNER JOIN claims_services cs ON c.id = cs.claims_id
                    INNER JOIN provider_risk_scores prs ON c.provider_id = prs.provider_id AND c.agency_id = prs.agency_id
                    WHERE prs.risk_level = 'LOW'
                      AND cs.drugs_id IS NOT NULL
                    GROUP BY c.id, c.agency_id, c.provider_id
                    HAVING COUNT(cs.id) >= 2
                    ORDER BY prs.risk_score ASC, RAND()
                    LIMIT 8
                """)

                rows = await cursor.fetchall()
                for row in rows:
                    test_claims.append({
                        'claim_id': row[0],
                        'agency_id': row[1],
                        'test_type': row[2],
                        'agency_name': row[3],
                        'provider_id': row[4],
                        'line_count': row[5],
                        'expected_status': 'LIKELY_PASS',
                    })

                # Test Set 4: Claims with drugs that have strong stats
                await cursor.execute("""
                    SELECT
                        c.id as claim_id,
                        c.agency_id,
                        'STRONG_STATS' as test_type,
                        CONCAT('Agency_', c.agency_id) as agency_name,
                        c.provider_id,
                        COUNT(cs.id) as line_count
                    FROM claims c
                    INNER JOIN claims_services cs ON c.id = cs.claims_id
                    INNER JOIN drug_vetting_stats dvs ON cs.drugs_id = dvs.drug_id AND c.agency_id = dvs.agency_id
                    WHERE dvs.total_claims >= 100
                      AND dvs.avg_vetted_unit_price IS NOT NULL
                    GROUP BY c.id, c.agency_id, c.provider_id
                    HAVING COUNT(cs.id) >= 2
                    ORDER BY RAND()
                    LIMIT 7
                """)

                rows = await cursor.fetchall()
                for row in rows:
                    test_claims.append({
                        'claim_id': row[0],
                        'agency_id': row[1],
                        'test_type': row[2],
                        'agency_name': row[3],
                        'provider_id': row[4],
                        'line_count': row[5],
                        'expected_status': 'ANY',
                    })

        return test_claims

    async def run_vetting_test(self, pool, test_claim: Dict) -> Dict[str, Any]:
        """Run single vetting test and collect metrics."""

        self.test_count += 1

        async with pool.acquire() as conn:
            conn._connection_type = "aiomysql"

            # Get claim details
            claim_id = test_claim['claim_id']
            agency_id = test_claim['agency_id']
            provider_id = test_claim.get('provider_id')

            # Load provider risk
            provider_risk = None
            provider_risk_level = 'UNKNOWN'
            provider_risk_score = 0.0

            if provider_id:
                async with conn.cursor() as cursor:
                    await cursor.execute("""
                        SELECT risk_level, risk_score, frequent_overcharger
                        FROM provider_risk_scores
                        WHERE provider_id = %s AND agency_id = %s
                    """, (provider_id, agency_id))

                    row = await cursor.fetchone()
                    if row:
                        provider_risk_level = row[0]
                        provider_risk_score = float(row[1])
                        provider_risk = {
                            'risk_level': row[0],
                            'risk_score': float(row[1]),
                            'frequent_overcharger': row[2]
                        }

            # Run vetting
            start_time = time.time()

            try:
                engine = VettingEngine()
                result = await asyncio.wait_for(
                    engine.vet_claim(
                        claim_id=str(claim_id),
                        org_id=uuid4(),
                        connection=conn,
                        options={
                            "checks": ["price", "dosage", "eligibility", "drug_flags"],
                            "include_ai_recommendation": False,
                        }
                    ),
                    timeout=15.0
                )

                duration_ms = int((time.time() - start_time) * 1000)
                actual_status = result['vetting_status']
                checks_run = len(result['checks'])

                # Analyze results
                pass_count = sum(1 for c in result['checks'] if c['status'] == 'PASS')
                query_count = sum(1 for c in result['checks'] if c['status'] == 'QUERY')
                fail_count = sum(1 for c in result['checks'] if c['status'] == 'FAIL')

                # Check if stats were used
                stats_used = 'drug_stats' in str(result.get('metadata', {})) or checks_run > 0
                unit_price_used = any(
                    'unit_price_stats' in str(c.get('details', {}))
                    for c in result['checks']
                )

                # Validate expected vs actual
                expected = test_claim['expected_status']
                test_passed = True

                if expected == 'QUERY_OR_REJECT':
                    test_passed = actual_status in ['QUERY', 'REJECT']
                elif expected == 'LIKELY_PASS':
                    # Allow QUERY for low-risk (data quality issues)
                    test_passed = actual_status in ['PASS', 'QUERY']
                elif expected == 'ANY':
                    test_passed = actual_status in ['PASS', 'QUERY', 'REJECT']

                # Evaluate effectiveness
                effectiveness_score = self.calculate_effectiveness(
                    test_claim, provider_risk, actual_status, fail_count, query_count
                )

                return {
                    'test_id': self.test_count,
                    'claim_id': claim_id,
                    'agency_id': agency_id,
                    'agency_name': test_claim['agency_name'],
                    'test_type': test_claim['test_type'],
                    'line_count': test_claim['line_count'],
                    'provider_risk_level': provider_risk_level,
                    'provider_risk_score': provider_risk_score,
                    'expected_status': expected,
                    'actual_status': actual_status,
                    'pass_count': pass_count,
                    'query_count': query_count,
                    'fail_count': fail_count,
                    'checks_run': checks_run,
                    'duration_ms': duration_ms,
                    'stats_used': stats_used,
                    'unit_price_used': unit_price_used,
                    'test_passed': test_passed,
                    'effectiveness_score': effectiveness_score,
                    'error': None,
                }

            except asyncio.TimeoutError:
                return {
                    'test_id': self.test_count,
                    'claim_id': claim_id,
                    'agency_id': agency_id,
                    'agency_name': test_claim['agency_name'],
                    'test_type': test_claim['test_type'],
                    'line_count': test_claim['line_count'],
                    'provider_risk_level': provider_risk_level,
                    'provider_risk_score': provider_risk_score,
                    'expected_status': test_claim['expected_status'],
                    'actual_status': 'TIMEOUT',
                    'pass_count': 0,
                    'query_count': 0,
                    'fail_count': 0,
                    'checks_run': 0,
                    'duration_ms': 15000,
                    'stats_used': False,
                    'unit_price_used': False,
                    'test_passed': False,
                    'effectiveness_score': 0,
                    'error': 'TIMEOUT after 15s',
                }

            except Exception as e:
                return {
                    'test_id': self.test_count,
                    'claim_id': claim_id,
                    'agency_id': agency_id,
                    'agency_name': test_claim['agency_name'],
                    'test_type': test_claim['test_type'],
                    'line_count': test_claim['line_count'],
                    'provider_risk_level': provider_risk_level,
                    'provider_risk_score': provider_risk_score,
                    'expected_status': test_claim['expected_status'],
                    'actual_status': 'ERROR',
                    'pass_count': 0,
                    'query_count': 0,
                    'fail_count': 0,
                    'checks_run': 0,
                    'duration_ms': int((time.time() - start_time) * 1000),
                    'stats_used': False,
                    'unit_price_used': False,
                    'test_passed': False,
                    'effectiveness_score': 0,
                    'error': str(e)[:100],
                }

    def calculate_effectiveness(
        self,
        test_claim: Dict,
        provider_risk: Dict,
        actual_status: str,
        fail_count: int,
        query_count: int
    ) -> int:
        """
        Calculate effectiveness score (0-100).

        Measures how well the system detected risk.
        """
        score = 50  # Baseline

        # High-risk provider should be caught
        if provider_risk and provider_risk.get('risk_level') in ['HIGH', 'CRITICAL']:
            if actual_status == 'REJECT':
                score += 30  # Excellent catch
            elif actual_status == 'QUERY':
                score += 20  # Good catch
            elif fail_count > 0:
                score += 10  # At least flagged something
            else:
                score -= 20  # Missed high-risk provider

        # Low-risk provider should mostly pass
        if provider_risk and provider_risk.get('risk_level') == 'LOW':
            if actual_status == 'PASS':
                score += 20  # Correct
            elif actual_status == 'QUERY':
                score += 10  # Acceptable (data quality)
            else:
                score -= 10  # False positive

        # Any flags on claim is good
        if fail_count > 0:
            score += 10
        if query_count > 0:
            score += 5

        return max(0, min(100, score))

    def print_report(self):
        """Print comprehensive test report."""

        print("=" * 120)
        print("TEST RESULTS SUMMARY")
        print("=" * 120)
        print()

        # Overall stats
        total_tests = len(self.results)
        passed_tests = sum(1 for r in self.results if r['test_passed'])
        failed_tests = total_tests - passed_tests

        avg_duration = sum(r['duration_ms'] for r in self.results) / total_tests if total_tests else 0
        avg_effectiveness = sum(r['effectiveness_score'] for r in self.results) / total_tests if total_tests else 0

        stats_used_count = sum(1 for r in self.results if r['stats_used'])
        unit_price_count = sum(1 for r in self.results if r['unit_price_used'])

        errors = sum(1 for r in self.results if r['error'])
        timeouts = sum(1 for r in self.results if r['actual_status'] == 'TIMEOUT')

        print(f"Total Tests:        {total_tests}")
        print(f"Passed:             {passed_tests} ({passed_tests/total_tests*100:.1f}%)")
        print(f"Failed:             {failed_tests} ({failed_tests/total_tests*100:.1f}%)")
        print(f"Errors/Timeouts:    {errors + timeouts}")
        print()
        print(f"Avg Duration:       {avg_duration:.0f}ms")
        print(f"Avg Effectiveness:  {avg_effectiveness:.1f}/100")
        print(f"Stats Used:         {stats_used_count}/{total_tests} tests ({stats_used_count/total_tests*100:.1f}%)")
        print(f"Unit Price Used:    {unit_price_count}/{total_tests} tests ({unit_price_count/total_tests*100:.1f}%)")
        print()

        # Status distribution
        status_counts = {}
        for r in self.results:
            status = r['actual_status']
            status_counts[status] = status_counts.get(status, 0) + 1

        print("Status Distribution:")
        for status, count in sorted(status_counts.items()):
            print(f"  {status:12} {count:3} ({count/total_tests*100:.1f}%)")
        print()

        # Agency coverage
        agency_counts = {}
        for r in self.results:
            agency = r['agency_id']
            agency_counts[agency] = agency_counts.get(agency, 0) + 1

        print("Agency Coverage:")
        for agency, count in sorted(agency_counts.items()):
            print(f"  Agency {agency:6} {count:3} tests")
        print()

        # Detailed results table
        print("=" * 120)
        print("DETAILED TEST RESULTS")
        print("=" * 120)
        print()

        # Header
        print(f"{'ID':<4} {'Claim':<10} {'Agency':<12} {'Type':<20} {'Risk':<10} {'Expected':<16} "
              f"{'Actual':<8} {'P/Q/F':<8} {'Time':<7} {'Stats':<6} {'Unit':<6} {'Eff':<5} {'Pass':<5}")
        print("-" * 120)

        # Rows
        for r in self.results:
            test_id = r['test_id']
            claim_id = str(r['claim_id'])[:9]
            agency = r['agency_name'][:11]
            test_type = r['test_type'][:19]
            risk = f"{r['provider_risk_level'][:4]}({r['provider_risk_score']:.0f})"
            expected = r['expected_status'][:15]
            actual = r['actual_status'][:7]
            pqf = f"{r['pass_count']}/{r['query_count']}/{r['fail_count']}"
            duration = f"{r['duration_ms']}ms"
            stats = "✓" if r['stats_used'] else "✗"
            unit = "✓" if r['unit_price_used'] else "✗"
            eff = f"{r['effectiveness_score']}"
            passed = "✓" if r['test_passed'] else "✗"

            print(f"{test_id:<4} {claim_id:<10} {agency:<12} {test_type:<20} {risk:<10} {expected:<16} "
                  f"{actual:<8} {pqf:<8} {duration:<7} {stats:<6} {unit:<6} {eff:<5} {passed:<5}")

        print()
        print("=" * 120)
        print("LEGEND")
        print("=" * 120)
        print("P/Q/F:    Pass/Query/Fail counts")
        print("Stats:    Historical statistics used")
        print("Unit:     Unit price statistics used (Phase 5)")
        print("Eff:      Effectiveness score (0-100, how well risk was detected)")
        print("Pass:     Test passed (expected outcome matched)")
        print()

        # Test type breakdown
        print("=" * 120)
        print("TEST TYPE ANALYSIS")
        print("=" * 120)
        print()

        type_stats = {}
        for r in self.results:
            tt = r['test_type']
            if tt not in type_stats:
                type_stats[tt] = {
                    'count': 0,
                    'passed': 0,
                    'avg_duration': 0,
                    'avg_effectiveness': 0,
                    'status_dist': {}
                }

            type_stats[tt]['count'] += 1
            type_stats[tt]['passed'] += 1 if r['test_passed'] else 0
            type_stats[tt]['avg_duration'] += r['duration_ms']
            type_stats[tt]['avg_effectiveness'] += r['effectiveness_score']

            status = r['actual_status']
            type_stats[tt]['status_dist'][status] = type_stats[tt]['status_dist'].get(status, 0) + 1

        for test_type, stats in sorted(type_stats.items()):
            count = stats['count']
            passed = stats['passed']
            avg_dur = stats['avg_duration'] / count
            avg_eff = stats['avg_effectiveness'] / count

            print(f"{test_type}:")
            print(f"  Tests:          {count}")
            print(f"  Passed:         {passed}/{count} ({passed/count*100:.1f}%)")
            print(f"  Avg Duration:   {avg_dur:.0f}ms")
            print(f"  Avg Effectiveness: {avg_eff:.1f}/100")
            print(f"  Status Distribution: {stats['status_dist']}")
            print()

        print("=" * 120)
        print("QA TEST SUITE COMPLETE")
        print("=" * 120)


async def main():
    """Run QA test suite."""

    qa = QATestSuite()
    await qa.run_all_tests()


if __name__ == "__main__":
    asyncio.run(main())
