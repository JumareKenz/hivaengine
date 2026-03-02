"""
Background connection health monitor.

Runs every CONNECTION_HEALTH_CHECK_INTERVAL seconds (default 4 hours = 14 400 s).
For each active org DB connection (including hidden legacy connections):

  1. Call DynamicConnectionManager.test_connection_by_row() — decrypt once,
     run SELECT 1 + tables_count, close immediately.
  2. Call OrgConnectionRepository.update_health_check() to persist result.
  3. If consecutive_test_failures >= CONNECTION_HEALTH_FAILURE_THRESHOLD (3):
       • Set status = 'error'
       • Send Telegram alert (severity=HIGH) via existing TelegramAlertManager.
  4. Evict the tested pool from DynamicConnectionManager after the test so the
     pool is re-created fresh on next query (avoids stale idle pools).

Wire-up in main.py lifespan:
  from app.services.connection_health_monitor import schedule_health_monitor
  pool_scheduler.add_job(
      monitor_all_connections,
      trigger="interval",
      seconds=settings.CONNECTION_HEALTH_CHECK_INTERVAL,
      id="connection_health_monitor",
  )

Observability
─────────────
Records hiva_connections_tested_total{status="success"|"failure"} in
AgencyMetrics whenever the prometheus_metrics module is available.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.health_monitor")

_FAILURE_THRESHOLD_DEFAULT = 3


async def monitor_all_connections(
    platform_pool=None,
    connection_manager=None,
    failure_threshold: int = _FAILURE_THRESHOLD_DEFAULT,
) -> Dict[str, Any]:
    """
    Health-check every active org DB connection.

    Parameters
    ──────────
    platform_pool       asyncpg.Pool for the platform metadata DB.  If None,
                        the function resolves it from the module-level singleton.
    connection_manager  DynamicConnectionManager singleton.  If None, resolved
                        from the module-level singleton.
    failure_threshold   Alert after this many consecutive failures (default 3).

    Returns
    ───────
    dict with keys: total, success, failure, alerts_sent
    """
    # Resolve singletons if not injected (for production use)
    if platform_pool is None:
        try:
            from app.core.platform_db import get_platform_db
            platform_pool = get_platform_db()
        except Exception as exc:
            logger.warning("Health monitor: platform DB not available: %s", exc)
            return {"total": 0, "success": 0, "failure": 0, "alerts_sent": 0}

    if connection_manager is None:
        try:
            from app.core.connection_manager import get_connection_manager
            connection_manager = get_connection_manager()
        except Exception as exc:
            logger.warning("Health monitor: connection manager not available: %s", exc)
            return {"total": 0, "success": 0, "failure": 0, "alerts_sent": 0}

    from app.repositories.org_connection_repo import OrgConnectionRepository

    repo = OrgConnectionRepository(platform_pool)

    try:
        connections: List[Dict[str, Any]] = await repo.list_all_active_for_monitoring()
    except Exception as exc:
        logger.error("Health monitor: failed to fetch connections: %s", exc)
        return {"total": 0, "success": 0, "failure": 0, "alerts_sent": 0}

    total = len(connections)
    successes = 0
    failures = 0
    alerts_sent = 0

    logger.info("Health monitor: checking %d connections", total)

    for conn_row in connections:
        conn_id = str(conn_row["id"])
        org_id = str(conn_row["org_id"])
        display_name = conn_row.get("display_name", conn_id)

        result = await _test_one(connection_manager, conn_row, org_id)
        success = result.get("success", False)
        error_msg = result.get("message") if not success else None

        # Persist health result
        try:
            updated = await repo.update_health_check(
                conn_id=conn_id,
                success=success,
                error=error_msg,
                failure_threshold=failure_threshold,
            )
        except Exception as exc:
            logger.error(
                "Health monitor: failed to update result for %s: %s", conn_id, exc
            )
            updated = {}

        if success:
            successes += 1
            logger.debug(
                "Health monitor: OK conn=%s org=%s latency=%sms",
                conn_id, org_id, result.get("latency_ms"),
            )
        else:
            failures += 1
            consecutive = updated.get("consecutive_test_failures", 0)
            logger.warning(
                "Health monitor: FAIL conn=%s org=%s consecutive=%d error=%s",
                conn_id, org_id, consecutive, error_msg,
            )

            # Alert when threshold reached (on every failure after threshold too)
            if consecutive >= failure_threshold:
                sent = await _send_alert(
                    org_id=org_id,
                    conn_id=conn_id,
                    display_name=display_name,
                    error=error_msg or "Connection test failed",
                    consecutive=consecutive,
                )
                if sent:
                    alerts_sent += 1

        # Evict pool so next query creates a fresh connection
        try:
            await connection_manager.evict_pool(conn_id)
        except Exception:
            pass

        # Record prometheus metric
        _record_metric(success)

    logger.info(
        "Health monitor: done total=%d ok=%d fail=%d alerts=%d",
        total, successes, failures, alerts_sent,
    )
    return {
        "total": total,
        "success": successes,
        "failure": failures,
        "alerts_sent": alerts_sent,
    }


async def _test_one(
    connection_manager,
    conn_row: Dict[str, Any],
    org_id: str,
) -> Dict[str, Any]:
    """Run a non-pooled connection test.  Never raises."""
    try:
        result = await asyncio.wait_for(
            connection_manager.test_connection_by_row(conn_row, org_id),
            timeout=30,
        )
        return result
    except asyncio.TimeoutError:
        return {"success": False, "message": "Health check timed out (>30s)"}
    except Exception as exc:
        return {"success": False, "message": str(exc)}


async def _send_alert(
    org_id: str,
    conn_id: str,
    display_name: str,
    error: str,
    consecutive: int,
) -> bool:
    """Send Telegram alert.  Returns True if sent, False otherwise."""
    try:
        from app.core.telegram_alerts import get_telegram_manager

        tg = get_telegram_manager()
        if not tg:
            logger.debug("Telegram not configured; skipping health alert")
            return False

        await tg.send_alert(
            message=(
                f"*DB Connection Health Check Failed*\n"
                f"Org: `{org_id}`\n"
                f"Connection: `{display_name}` (`{conn_id}`)\n"
                f"Consecutive failures: {consecutive}\n"
                f"Error: `{error[:200]}`"
            ),
            severity="HIGH",
            state_code=None,
            details={
                "org_id": org_id,
                "conn_id": conn_id,
                "consecutive_failures": consecutive,
            },
        )
        return True
    except Exception as exc:
        logger.warning("Health monitor: Telegram alert failed: %s", exc)
        return False


def _record_metric(success: bool) -> None:
    """Increment hiva_connections_tested_total in AgencyMetrics."""
    try:
        from app.core.prometheus_metrics import agency_metrics

        status = "success" if success else "failure"
        agency_metrics.connections_tested_total.labels(status=status).inc()
    except Exception:
        pass
