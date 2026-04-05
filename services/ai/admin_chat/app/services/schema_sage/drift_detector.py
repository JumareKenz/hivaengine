"""
Drift Detection — compares a fresh crawled schema against stored semantic mappings.

Classifies changes as:
  breaking  – mapped column/table removed → mark stale, pause semantic mode
  additive  – new table/column detected → auto-map proposal, non-blocking
  cosmetic  – type changes, row count drift → auto-update silently
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from app.services.schema_sage.models import DriftChange, DriftReport

logger = logging.getLogger("hiva.sage.drift")


def _column_set(table: Dict[str, Any]) -> Dict[str, str]:
    """Returns {col_name: data_type} for a table dict."""
    return {
        c.get("name", c.get("physical_column", "")): c.get("type", c.get("data_type", ""))
        for c in table.get("columns", [])
    }


def diff_schemas(
    connection_id: str,
    org_id: str,
    old_schema: Dict[str, Any],
    new_schema: Dict[str, Any],
) -> DriftReport:
    """
    Compare two raw schema snapshots and produce a DriftReport.
    Both schemas use the format produced by schema_discovery.py.
    """
    report = DriftReport(connection_id=connection_id, org_id=org_id)

    old_tables: Dict[str, Dict[str, Any]] = {
        t["name"]: t for t in old_schema.get("tables", [])
    }
    new_tables: Dict[str, Dict[str, Any]] = {
        t["name"]: t for t in new_schema.get("tables", [])
    }

    # Dropped tables
    for tbl_name in old_tables:
        if tbl_name not in new_tables:
            report.breaking.append(DriftChange(
                drift_type="breaking",
                affected_object=tbl_name,
                change_description=f"Table '{tbl_name}' was removed from the database",
                old_value={"table": tbl_name},
                new_value=None,
            ))

    # New tables
    for tbl_name in new_tables:
        if tbl_name not in old_tables:
            report.additive.append(DriftChange(
                drift_type="additive",
                affected_object=tbl_name,
                change_description=f"New table '{tbl_name}' detected",
                old_value=None,
                new_value={"table": tbl_name, "column_count": len(new_tables[tbl_name].get("columns", []))},
            ))

    # Column-level diff for tables in both
    for tbl_name in old_tables:
        if tbl_name not in new_tables:
            continue
        old_cols = _column_set(old_tables[tbl_name])
        new_cols = _column_set(new_tables[tbl_name])

        # Dropped columns
        for col_name in old_cols:
            if col_name not in new_cols:
                report.breaking.append(DriftChange(
                    drift_type="breaking",
                    affected_object=f"{tbl_name}.{col_name}",
                    change_description=f"Column '{col_name}' was removed from table '{tbl_name}'",
                    old_value={"type": old_cols[col_name]},
                    new_value=None,
                ))

        # New columns
        for col_name in new_cols:
            if col_name not in old_cols:
                report.additive.append(DriftChange(
                    drift_type="additive",
                    affected_object=f"{tbl_name}.{col_name}",
                    change_description=f"New column '{col_name}' in table '{tbl_name}'",
                    old_value=None,
                    new_value={"type": new_cols[col_name]},
                ))

        # Type changes
        for col_name in old_cols:
            if col_name in new_cols and old_cols[col_name] != new_cols[col_name]:
                old_t, new_t = old_cols[col_name], new_cols[col_name]
                # Classify: widening is cosmetic, narrowing is breaking
                if _is_narrowing(old_t, new_t):
                    report.breaking.append(DriftChange(
                        drift_type="breaking",
                        affected_object=f"{tbl_name}.{col_name}",
                        change_description=f"Column '{tbl_name}.{col_name}' type changed: {old_t} → {new_t} (narrowing)",
                        old_value={"type": old_t},
                        new_value={"type": new_t},
                    ))
                else:
                    report.cosmetic.append(DriftChange(
                        drift_type="cosmetic",
                        affected_object=f"{tbl_name}.{col_name}",
                        change_description=f"Column '{tbl_name}.{col_name}' type changed: {old_t} → {new_t}",
                        old_value={"type": old_t},
                        new_value={"type": new_t},
                    ))

        # Row count anomaly (>50% change = cosmetic flag)
        old_rows = old_tables[tbl_name].get("estimated_rows", 0)
        new_rows = new_tables[tbl_name].get("estimated_rows", 0)
        if old_rows > 100 and new_rows > 0:
            ratio = abs(new_rows - old_rows) / old_rows
            if ratio > 0.5:
                report.cosmetic.append(DriftChange(
                    drift_type="cosmetic",
                    affected_object=tbl_name,
                    change_description=f"Row count anomaly in '{tbl_name}': {old_rows:,} → {new_rows:,} ({ratio:.0%} change)",
                    old_value={"rows": old_rows},
                    new_value={"rows": new_rows},
                ))

    return report


def _is_narrowing(old_type: str, new_type: str) -> bool:
    """Heuristic: is this a narrowing type change?"""
    old_l, new_l = old_type.lower(), new_type.lower()
    # text → varchar is narrowing; varchar → text is widening
    widening_pairs = [
        ("varchar", "text"), ("char", "text"), ("char", "varchar"),
        ("int", "bigint"), ("smallint", "int"), ("smallint", "bigint"),
        ("float", "double"), ("numeric", "double"),
    ]
    for w_old, w_new in widening_pairs:
        if w_old in old_l and w_new in new_l:
            return False  # widening
    return True  # assume narrowing when type actually changed


async def apply_drift(
    report: DriftReport,
    platform_pool,
) -> int:
    """
    Persist drift events to sage_drift_log and update mappings.
    Breaking changes mark mappings as stale and update Qdrant.
    Returns total change count.
    """
    if report.total_changes == 0:
        return 0

    connection_id = report.connection_id
    org_id = report.org_id
    now = datetime.now(timezone.utc)
    count = 0

    async with platform_pool.acquire() as db:
        all_changes = report.breaking + report.additive + report.cosmetic
        for change in all_changes:
            try:
                await db.execute(
                    """
                    INSERT INTO sage_drift_log
                        (id, connection_id, org_id, drift_type, affected_object,
                         change_description, old_value, new_value, auto_resolved,
                         admin_notified, detected_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9,$10,$11)
                    """,
                    str(uuid.uuid4()), connection_id, org_id,
                    change.drift_type, change.affected_object,
                    change.change_description,
                    json.dumps(change.old_value),
                    json.dumps(change.new_value),
                    change.drift_type == "cosmetic",  # cosmetic auto-resolved
                    False,
                    now,
                )
                count += 1
            except Exception as exc:
                logger.debug("Drift log insert failed: %s", exc)

        # Mark breaking changes as stale in semantic_mappings
        for change in report.breaking:
            obj = change.affected_object
            if "." in obj:
                tbl_name = obj.split(".")[0]
            else:
                tbl_name = obj

            try:
                await db.execute(
                    "UPDATE sage_semantic_mappings SET onboarding_status = 'stale', "
                    "updated_at = NOW() WHERE connection_id = $1 AND physical_table = $2",
                    connection_id, tbl_name,
                )
            except Exception as exc:
                logger.debug("Stale marking failed for %s: %s", tbl_name, exc)

            # Mark stale in Qdrant
            try:
                from app.services.schema_sage import qdrant_store
                qdrant_store.mark_stale(org_id, connection_id, tbl_name)
            except Exception:
                pass

    if report.breaking:
        logger.warning(
            "DRIFT: %d breaking changes for conn=%s — semantic mode paused for affected tables",
            len(report.breaking), connection_id,
        )

    return count
