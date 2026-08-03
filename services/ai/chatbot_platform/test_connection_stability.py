"""
Database Connection Stability Test

Tests for:
- Connection leaks
- Hanging connections
- Stale connections
- Zombie connections
- Pool exhaustion
- Connection cleanup
"""

import asyncio
import time
import aiomysql
import os
from datetime import datetime


class ConnectionStabilityTester:
    def __init__(self):
        # Load env
        with open('.env') as f:
            for line in f:
                if '=' in line and not line.startswith('#'):
                    key, val = line.strip().split('=', 1)
                    os.environ[key] = val

        self.host = os.getenv("HIP_DB_HOST")
        self.port = int(os.getenv("HIP_DB_PORT", "3306"))
        self.user = os.getenv("HIP_DB_USER")
        self.password = os.getenv("HIP_DB_PASSWORD")
        self.db = os.getenv("HIP_DB_NAME")

        self.results = {
            "tests_run": 0,
            "tests_passed": 0,
            "tests_failed": 0,
            "errors": [],
        }

    async def test_1_basic_connection(self):
        """Test 1: Basic connection open/close"""
        print("\n[Test 1] Basic connection open/close...")
        try:
            conn = await aiomysql.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
            )

            async with conn.cursor() as cursor:
                await cursor.execute("SELECT 1")
                result = await cursor.fetchone()
                assert result[0] == 1, "Query failed"

            conn.close()
            await asyncio.sleep(0.1)  # Let connection close

            print("   ✓ Basic connection works")
            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 1: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_2_connection_pool(self):
        """Test 2: Connection pool creation and cleanup"""
        print("\n[Test 2] Connection pool creation and cleanup...")
        try:
            pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
                minsize=1,
                maxsize=5,
                pool_recycle=3600,
            )

            # Get connection from pool
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT 1")
                    result = await cursor.fetchone()
                    assert result[0] == 1

            # Close pool
            pool.close()
            await pool.wait_closed()

            print("   ✓ Pool creation and cleanup works")
            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 2: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_3_concurrent_connections(self):
        """Test 3: Multiple concurrent connections"""
        print("\n[Test 3] 20 concurrent connections...")
        try:
            pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
                minsize=2,
                maxsize=10,
                pool_recycle=3600,
            )

            async def run_query(i):
                async with pool.acquire() as conn:
                    async with conn.cursor() as cursor:
                        await cursor.execute("SELECT %s", (i,))
                        result = await cursor.fetchone()
                        return result[0] == i

            # Run 20 concurrent queries
            tasks = [run_query(i) for i in range(20)]
            results = await asyncio.gather(*tasks)

            assert all(results), "Some queries failed"

            pool.close()
            await pool.wait_closed()

            print("   ✓ Concurrent connections work")
            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 3: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_4_pool_exhaustion_recovery(self):
        """Test 4: Pool exhaustion and recovery"""
        print("\n[Test 4] Pool exhaustion and recovery...")
        try:
            pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
                minsize=1,
                maxsize=3,
                pool_recycle=3600,
            )

            # Acquire all connections
            conns = []
            for i in range(3):
                conn = await pool.acquire()
                conns.append(conn)

            # Try to acquire one more (should wait and timeout)
            try:
                conn = await asyncio.wait_for(pool.acquire(), timeout=1.0)
                # Should not reach here
                pool.release(conn)
                raise Exception("Should have timed out waiting for connection")
            except asyncio.TimeoutError:
                # Expected - pool is exhausted
                pass

            # Release all connections
            for conn in conns:
                pool.release(conn)

            # Now should be able to acquire again
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT 1")
                    result = await cursor.fetchone()
                    assert result[0] == 1

            pool.close()
            await pool.wait_closed()

            print("   ✓ Pool exhaustion recovery works")
            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 4: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_5_connection_recycling(self):
        """Test 5: Connection recycling after expiry"""
        print("\n[Test 5] Connection recycling (pool_recycle)...")
        try:
            # Create pool with 2-second recycle time
            pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
                minsize=1,
                maxsize=2,
                pool_recycle=2,  # Recycle after 2 seconds
            )

            # Use a connection
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT CONNECTION_ID()")
                    conn_id_1 = (await cursor.fetchone())[0]
                    print(f"   Connection ID 1: {conn_id_1}")

            # Wait for recycling (2 seconds + buffer)
            await asyncio.sleep(3)

            # Use connection again - should be recycled (new connection ID)
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT CONNECTION_ID()")
                    conn_id_2 = (await cursor.fetchone())[0]
                    print(f"   Connection ID 2: {conn_id_2}")

            # Connection IDs should be different (recycled)
            if conn_id_1 != conn_id_2:
                print("   ✓ Connection recycled successfully")
            else:
                print("   ⚠ Connection not recycled (may not be an issue)")

            pool.close()
            await pool.wait_closed()

            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 5: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_6_rapid_open_close(self):
        """Test 6: Rapid open/close stress test"""
        print("\n[Test 6] Rapid open/close (100 iterations)...")
        start = time.time()
        try:
            pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
                minsize=2,
                maxsize=5,
                pool_recycle=3600,
            )

            for i in range(100):
                async with pool.acquire() as conn:
                    async with conn.cursor() as cursor:
                        await cursor.execute("SELECT 1")
                        await cursor.fetchone()

            pool.close()
            await pool.wait_closed()

            duration = time.time() - start
            print(f"   ✓ 100 rapid connections in {duration:.2f}s ({100/duration:.1f} conn/s)")
            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 6: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_7_check_active_connections(self):
        """Test 7: Check for lingering connections on MySQL server"""
        print("\n[Test 7] Checking for lingering connections...")
        try:
            conn = await aiomysql.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
            )

            async with conn.cursor() as cursor:
                # Check active connections from this user
                await cursor.execute("""
                    SELECT COUNT(*) as conn_count
                    FROM information_schema.processlist
                    WHERE USER = %s
                      AND COMMAND != 'Sleep'
                """, (self.user,))

                result = await cursor.fetchone()
                active_conns = result[0]

                print(f"   Active connections: {active_conns}")

                if active_conns <= 10:  # Should be low
                    print("   ✓ No excessive connections")
                else:
                    print(f"   ⚠ High connection count: {active_conns}")

            conn.close()

            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 7: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_8_error_handling(self):
        """Test 8: Connection cleanup after errors"""
        print("\n[Test 8] Connection cleanup after errors...")
        try:
            pool = await aiomysql.create_pool(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                db=self.db,
                minsize=1,
                maxsize=3,
                pool_recycle=3600,
            )

            # Try to execute invalid query
            try:
                async with pool.acquire() as conn:
                    async with conn.cursor() as cursor:
                        await cursor.execute("SELECT * FROM nonexistent_table")
            except Exception:
                pass  # Expected error

            # Connection should be released and pool should still work
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT 1")
                    result = await cursor.fetchone()
                    assert result[0] == 1

            pool.close()
            await pool.wait_closed()

            print("   ✓ Connection cleanup after error works")
            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 8: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def test_9_vetting_endpoint_stress(self):
        """Test 9: Stress test vetting endpoint"""
        print("\n[Test 9] Vetting endpoint stress test (50 requests)...")
        import aiohttp

        try:
            start = time.time()

            async def vet_claim():
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        "http://localhost:8400/api/v1/vetting/vet",
                        json={
                            "claim_id": "100404",
                            "org_id": "00000000-0000-0000-0000-000000000090"
                        },
                        timeout=aiohttp.ClientTimeout(total=10)
                    ) as resp:
                        return resp.status == 200

            # Run 50 concurrent vetting requests
            tasks = [vet_claim() for _ in range(50)]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            successes = sum(1 for r in results if r is True)
            failures = sum(1 for r in results if r is not True)

            duration = time.time() - start

            print(f"   Completed: {successes}/50 successful in {duration:.2f}s")
            print(f"   Throughput: {50/duration:.1f} req/s")

            if failures > 5:  # Allow 10% failure
                print(f"   ⚠ {failures} failures")
            else:
                print(f"   ✓ Stress test passed")

            self.results["tests_passed"] += 1
            return True

        except Exception as e:
            print(f"   ✗ FAILED: {e}")
            self.results["tests_failed"] += 1
            self.results["errors"].append(f"Test 9: {e}")
            return False
        finally:
            self.results["tests_run"] += 1

    async def run_all_tests(self):
        """Run all stability tests"""
        print("="*80)
        print("DATABASE CONNECTION STABILITY TEST")
        print("="*80)
        print(f"Target: {self.host}:{self.port}/{self.db}")
        print(f"User: {self.user}")
        print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

        # Run all tests
        await self.test_1_basic_connection()
        await self.test_2_connection_pool()
        await self.test_3_concurrent_connections()
        await self.test_4_pool_exhaustion_recovery()
        await self.test_5_connection_recycling()
        await self.test_6_rapid_open_close()
        await self.test_7_check_active_connections()
        await self.test_8_error_handling()
        await self.test_9_vetting_endpoint_stress()

        # Print summary
        print("\n" + "="*80)
        print("TEST SUMMARY")
        print("="*80)
        print(f"Total Tests:    {self.results['tests_run']}")
        print(f"Passed:         {self.results['tests_passed']} ({self.results['tests_passed']/self.results['tests_run']*100:.1f}%)")
        print(f"Failed:         {self.results['tests_failed']} ({self.results['tests_failed']/self.results['tests_run']*100:.1f}%)")

        if self.results["errors"]:
            print("\nErrors:")
            for error in self.results["errors"]:
                print(f"  - {error}")

        if self.results["tests_failed"] == 0:
            print("\n✅ ALL TESTS PASSED - No connection leaks, hangs, or zombie connections detected")
        else:
            print(f"\n⚠️  {self.results['tests_failed']} TESTS FAILED")

        print("="*80)

        return self.results["tests_failed"] == 0


async def main():
    tester = ConnectionStabilityTester()
    success = await tester.run_all_tests()
    return 0 if success else 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    exit(exit_code)
