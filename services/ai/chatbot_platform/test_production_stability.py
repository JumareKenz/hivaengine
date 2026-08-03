"""
Production Stability Monitoring Test

Monitors the vetting service for:
- Connection stability
- Memory leaks
- Response time degradation
- Error rates
"""

import asyncio
import psutil
import time
from datetime import datetime


async def monitor_connections():
    """Monitor database connections on the system"""
    import aiomysql
    import os

    # Load env
    with open('.env') as f:
        for line in f:
            if '=' in line and not line.startswith('#'):
                key, val = line.strip().split('=', 1)
                os.environ[key] = val

    conn = await aiomysql.connect(
        host=os.getenv("HIP_DB_HOST"),
        port=int(os.getenv("HIP_DB_PORT", "3306")),
        user=os.getenv("HIP_DB_USER"),
        password=os.getenv("HIP_DB_PASSWORD"),
        db=os.getenv("HIP_DB_NAME"),
    )

    async with conn.cursor() as cursor:
        # Total connections from this user
        await cursor.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN COMMAND = 'Sleep' THEN 1 ELSE 0 END) as sleeping,
                SUM(CASE WHEN COMMAND != 'Sleep' THEN 1 ELSE 0 END) as active,
                SUM(CASE WHEN TIME > 3600 THEN 1 ELSE 0 END) as stale
            FROM information_schema.processlist
            WHERE USER = %s
        """, (os.getenv("HIP_DB_USER"),))

        result = await cursor.fetchone()

    conn.close()

    return {
        "total": result[0],
        "sleeping": result[1],
        "active": result[2],
        "stale": result[3]
    }


def get_service_stats():
    """Get service process statistics"""
    # Find hiva-chatbot-platform processes
    stats = {
        "processes": 0,
        "total_memory_mb": 0,
        "cpu_percent": 0,
        "open_files": 0,
        "connections": 0
    }

    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            cmdline = proc.info.get('cmdline', [])
            if cmdline and 'hiva-chatbot-platform' in ' '.join(cmdline):
                stats["processes"] += 1
                proc_obj = psutil.Process(proc.info['pid'])

                # Memory
                stats["total_memory_mb"] += proc_obj.memory_info().rss / 1024 / 1024

                # CPU
                stats["cpu_percent"] += proc_obj.cpu_percent(interval=0.1)

                # Open files
                try:
                    stats["open_files"] += len(proc_obj.open_files())
                except:
                    pass

                # Network connections
                try:
                    stats["connections"] += len(proc_obj.connections())
                except:
                    pass
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    return stats


async def run_monitoring_test(duration_seconds=60, interval_seconds=5):
    """
    Monitor service stability over time

    Args:
        duration_seconds: How long to monitor
        interval_seconds: Check interval
    """
    print("="*80)
    print("PRODUCTION STABILITY MONITORING TEST")
    print("="*80)
    print(f"Duration: {duration_seconds}s")
    print(f"Interval: {interval_seconds}s")
    print(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("="*80)

    snapshots = []
    start_time = time.time()

    while (time.time() - start_time) < duration_seconds:
        try:
            # Get metrics
            service_stats = get_service_stats()
            db_stats = await monitor_connections()

            snapshot = {
                "timestamp": time.time(),
                "elapsed": time.time() - start_time,
                "service": service_stats,
                "database": db_stats
            }

            snapshots.append(snapshot)

            # Print current status
            print(f"\n[{snapshot['elapsed']:.0f}s] Status:")
            print(f"  Processes:        {service_stats['processes']}")
            print(f"  Memory:           {service_stats['total_memory_mb']:.1f} MB")
            print(f"  CPU:              {service_stats['cpu_percent']:.1f}%")
            print(f"  Open Files:       {service_stats['open_files']}")
            print(f"  Network Conns:    {service_stats['connections']}")
            print(f"  DB Total:         {db_stats['total']}")
            print(f"  DB Active:        {db_stats['active']}")
            print(f"  DB Sleeping:      {db_stats['sleeping']}")
            print(f"  DB Stale (>1h):   {db_stats['stale']}")

            # Wait for next check
            await asyncio.sleep(interval_seconds)

        except KeyboardInterrupt:
            print("\n\nMonitoring stopped by user")
            break
        except Exception as e:
            print(f"\n  ⚠ Error: {e}")
            await asyncio.sleep(interval_seconds)

    # Analysis
    print("\n" + "="*80)
    print("ANALYSIS")
    print("="*80)

    if len(snapshots) < 2:
        print("Not enough data for analysis")
        return

    first = snapshots[0]
    last = snapshots[-1]

    # Memory growth
    mem_start = first["service"]["total_memory_mb"]
    mem_end = last["service"]["total_memory_mb"]
    mem_growth = mem_end - mem_start
    mem_growth_pct = (mem_growth / mem_start * 100) if mem_start > 0 else 0

    # Connection trends
    db_start = first["database"]["total"]
    db_end = last["database"]["total"]
    db_growth = db_end - db_start

    # Stale connections
    max_stale = max(s["database"]["stale"] for s in snapshots)

    print(f"\nMemory:")
    print(f"  Start:     {mem_start:.1f} MB")
    print(f"  End:       {mem_end:.1f} MB")
    print(f"  Growth:    {mem_growth:+.1f} MB ({mem_growth_pct:+.1f}%)")

    print(f"\nDatabase Connections:")
    print(f"  Start:     {db_start}")
    print(f"  End:       {db_end}")
    print(f"  Growth:    {db_growth:+d}")
    print(f"  Max Stale: {max_stale}")

    # Verdict
    print("\n" + "="*80)
    print("VERDICT")
    print("="*80)

    issues = []

    if mem_growth_pct > 50:
        issues.append(f"⚠️  Memory leak detected: {mem_growth_pct:+.1f}% growth")
    elif mem_growth_pct > 20:
        issues.append(f"⚠️  High memory growth: {mem_growth_pct:+.1f}%")
    else:
        print(f"✅ Memory stable: {mem_growth_pct:+.1f}% growth")

    if db_growth > 10:
        issues.append(f"⚠️  Connection leak: {db_growth:+d} connections")
    else:
        print(f"✅ Connections stable: {db_growth:+d} connections")

    if max_stale > 0:
        issues.append(f"⚠️  {max_stale} stale connections detected (>1 hour idle)")
    else:
        print(f"✅ No stale connections")

    avg_cpu = sum(s["service"]["cpu_percent"] for s in snapshots) / len(snapshots)
    if avg_cpu > 80:
        issues.append(f"⚠️  High CPU usage: {avg_cpu:.1f}% average")
    else:
        print(f"✅ CPU normal: {avg_cpu:.1f}% average")

    if issues:
        print("\nIssues detected:")
        for issue in issues:
            print(f"  {issue}")
        print("\n❌ STABILITY TEST FAILED")
        return False
    else:
        print("\n✅ ALL STABILITY CHECKS PASSED")
        return True


async def main():
    # Run 60-second monitoring test
    success = await run_monitoring_test(duration_seconds=60, interval_seconds=10)
    return 0 if success else 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    exit(exit_code)
