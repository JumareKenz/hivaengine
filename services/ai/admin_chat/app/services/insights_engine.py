"""
InsightsEngine – pre-built analytics insight types for org databases.

Five built-in insight types
────────────────────────────
  monthly_summary      Claims volume, approval rate, total disbursed this month
  top_diagnoses        Top 10 diagnosis codes by frequency
  claims_trend         Month-over-month claims volume for last 12 months
  facility_performance Top/bottom facilities by approval rate and volume
  anomaly_detection    Claims with amounts 3σ above average (potential outliers)

Pipeline per insight type
──────────────────────────
1. Select the deterministic SQL template for the insight type.
2. Run it through universal_sql_sanitizer (as a safety net).
3. Execute via DynamicConnectionManager.
4. Call GroqClient to produce a 150-250 word narrative.
5. Audit log the execution.

Legacy fallback
───────────────
If connection_id is None, the engine falls back to the legacy HIP MySQL
pool (database_service) with the same template queries.

PII redaction
─────────────
Narrative text is scanned with the same regex patterns as org_sql_pipeline.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.services.groq_client import groq_client
from app.services.universal_sql_sanitizer import sanitize
from app.core.connection_manager import DynamicConnectionManager
from app.core.credential_crypto import CredentialCrypto
from app.repositories.org_connection_repo import (
    OrgConnectionRepository,
    QueryAuditRepository,
)

logger = logging.getLogger("hiva.insights_engine")

# PII redaction (same as org_sql_pipeline)
_PII_PATTERNS = [
    (re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"\b(\+234|0)[789]\d{9}\b"), "[REDACTED_PHONE]"),
    (re.compile(r"\b\d{11}\b"), "[REDACTED_NIN]"),
]


def _redact_pii(text: str) -> str:
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# ── SQL templates ─────────────────────────────────────────────────────────────
# Each template supports both MySQL and PostgreSQL via a dict keyed by db_type.
# Use {start_date} / {end_date} placeholders when period is specified.
# The SELECT-start and read-only rules are enforced by the sanitizer.

_SQL_TEMPLATES: Dict[str, Dict[str, str]] = {
    "monthly_summary": {
        "mysql": (
            "SELECT "
            "  COUNT(*) AS total_claims, "
            "  SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved, "
            "  SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END) AS rejected, "
            "  ROUND(100.0 * SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) / COUNT(*), 2) AS approval_rate_pct, "
            "  COALESCE(SUM(amount), 0) AS total_disbursed "
            "FROM claims "
            "WHERE YEAR(created_at) = YEAR(CURDATE()) "
            "  AND MONTH(created_at) = MONTH(CURDATE())"
        ),
        "postgresql": (
            "SELECT "
            "  COUNT(*) AS total_claims, "
            "  SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved, "
            "  SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END) AS rejected, "
            "  ROUND(100.0 * SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) / COUNT(*), 2) AS approval_rate_pct, "
            "  COALESCE(SUM(amount), 0) AS total_disbursed "
            "FROM claims "
            "WHERE DATE_TRUNC('month', created_at) = DATE_TRUNC('month', NOW())"
        ),
    },
    "top_diagnoses": {
        "mysql": (
            "SELECT diagnosis_code, diagnosis_name, COUNT(*) AS frequency "
            "FROM claims "
            "WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 90 DAY) "
            "GROUP BY diagnosis_code, diagnosis_name "
            "ORDER BY frequency DESC"
        ),
        "postgresql": (
            "SELECT diagnosis_code, diagnosis_name, COUNT(*) AS frequency "
            "FROM claims "
            "WHERE created_at >= NOW() - INTERVAL '90 days' "
            "GROUP BY diagnosis_code, diagnosis_name "
            "ORDER BY frequency DESC"
        ),
    },
    "claims_trend": {
        "mysql": (
            "SELECT "
            "  DATE_FORMAT(created_at, '%Y-%m') AS month, "
            "  COUNT(*) AS claims_count, "
            "  COALESCE(SUM(amount), 0) AS total_amount "
            "FROM claims "
            "WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH) "
            "GROUP BY DATE_FORMAT(created_at, '%Y-%m') "
            "ORDER BY month ASC"
        ),
        "postgresql": (
            "SELECT "
            "  TO_CHAR(DATE_TRUNC('month', created_at), 'YYYY-MM') AS month, "
            "  COUNT(*) AS claims_count, "
            "  COALESCE(SUM(amount), 0) AS total_amount "
            "FROM claims "
            "WHERE created_at >= NOW() - INTERVAL '12 months' "
            "GROUP BY DATE_TRUNC('month', created_at) "
            "ORDER BY month ASC"
        ),
    },
    "facility_performance": {
        "mysql": (
            "SELECT "
            "  facility_name, "
            "  facility_code, "
            "  COUNT(*) AS total_claims, "
            "  SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved, "
            "  ROUND(100.0 * SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) / COUNT(*), 2) AS approval_rate_pct, "
            "  COALESCE(SUM(amount), 0) AS total_disbursed "
            "FROM claims "
            "WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 30 DAY) "
            "GROUP BY facility_name, facility_code "
            "ORDER BY total_claims DESC"
        ),
        "postgresql": (
            "SELECT "
            "  facility_name, "
            "  facility_code, "
            "  COUNT(*) AS total_claims, "
            "  SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved, "
            "  ROUND(100.0 * SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) / COUNT(*), 2) AS approval_rate_pct, "
            "  COALESCE(SUM(amount), 0) AS total_disbursed "
            "FROM claims "
            "WHERE created_at >= NOW() - INTERVAL '30 days' "
            "GROUP BY facility_name, facility_code "
            "ORDER BY total_claims DESC"
        ),
    },
    "anomaly_detection": {
        "mysql": (
            "SELECT id, facility_name, diagnosis_code, amount, created_at, status "
            "FROM claims "
            "WHERE amount > ("
            "  SELECT AVG(amount) + 3 * STDDEV(amount) FROM claims "
            "  WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 90 DAY)"
            ") "
            "AND created_at >= DATE_SUB(CURDATE(), INTERVAL 90 DAY) "
            "ORDER BY amount DESC"
        ),
        "postgresql": (
            "WITH stats AS ("
            "  SELECT AVG(amount) + 3 * STDDEV(amount) AS threshold "
            "  FROM claims "
            "  WHERE created_at >= NOW() - INTERVAL '90 days'"
            ") "
            "SELECT c.id, c.facility_name, c.diagnosis_code, c.amount, c.created_at, c.status "
            "FROM claims c, stats "
            "WHERE c.amount > stats.threshold "
            "  AND c.created_at >= NOW() - INTERVAL '90 days' "
            "ORDER BY c.amount DESC"
        ),
    },
}

# Insight-type to human-readable name for narration
_INSIGHT_LABELS = {
    "monthly_summary": "Monthly Claims Summary",
    "top_diagnoses": "Top Diagnoses (Last 90 Days)",
    "claims_trend": "12-Month Claims Trend",
    "facility_performance": "Facility Performance (Last 30 Days)",
    "anomaly_detection": "Anomalous Claims (Last 90 Days)",
}


class InsightsEngine:
    """
    Pre-built insight generator for org databases.

    Parameters
    ──────────
    platform_pool       asyncpg.Pool for platform metadata DB (or None).
    connection_manager  DynamicConnectionManager singleton (or None).
    crypto              CredentialCrypto singleton (or None).
    """

    def __init__(
        self,
        platform_pool,
        connection_manager: Optional[DynamicConnectionManager],
        crypto: Optional[CredentialCrypto],
    ):
        self._platform_pool = platform_pool
        self._mgr = connection_manager
        self._crypto = crypto

    async def generate(
        self,
        insight_type: str,
        org_id: str,
        user_id: str,
        connection_id: Optional[str] = None,
        period: Optional[Dict[str, str]] = None,
        dimensions: Optional[List[str]] = None,
        format: str = "narrative",
    ) -> Dict[str, Any]:
        """
        Run the insight pipeline and return a result dict matching InsightResponse.

        Returns
        ───────
        Dict with keys: insight_id, insight_type, narrative, key_metrics,
                        generated_at, execution_ms, error (if any)
        """
        t_start = time.monotonic()
        insight_id = str(uuid.uuid4())
        generated_at = datetime.now(timezone.utc)

        if insight_type not in _SQL_TEMPLATES:
            return _error_result(
                insight_id, insight_type, generated_at,
                f"Unknown insight_type: {insight_type!r}. "
                f"Valid types: {list(_SQL_TEMPLATES.keys())}",
                t_start,
            )

        # ── Resolve connection ─────────────────────────────────────────────────
        conn_row: Optional[Dict[str, Any]] = None
        db_type = "mysql"

        if connection_id and self._platform_pool:
            repo = OrgConnectionRepository(self._platform_pool)
            conn_row = await repo.get_by_id(connection_id, org_id)
            if conn_row:
                db_type = conn_row.get("db_type", "mysql")

        elif self._platform_pool and not connection_id:
            # Try org primary
            repo = OrgConnectionRepository(self._platform_pool)
            conn_row = await repo.get_primary(org_id)
            if conn_row:
                db_type = conn_row.get("db_type", "mysql")

        # ── Build SQL ──────────────────────────────────────────────────────────
        template = _SQL_TEMPLATES[insight_type]
        sql_template = template.get(db_type, template.get("mysql", ""))

        # Sanitize (safety net)
        clean_sql, san_err = sanitize(sql_template, dialect=db_type, max_rows=100)
        if san_err:
            return _error_result(
                insight_id, insight_type, generated_at,
                f"Template SQL rejected by sanitizer: {san_err}",
                t_start,
            )
        sql = clean_sql

        # ── Execute ────────────────────────────────────────────────────────────
        data: Optional[List[Dict[str, Any]]] = None
        exec_error: Optional[str] = None

        if conn_row and self._mgr:
            data, exec_error = await self._execute_via_manager(sql, conn_row, org_id, db_type)
        else:
            data, exec_error = await self._execute_legacy(sql)

        t_exec_ms = int((time.monotonic() - t_start) * 1000)

        # ── Audit ──────────────────────────────────────────────────────────────
        if self._platform_pool:
            try:
                audit = QueryAuditRepository(self._platform_pool)
                await audit.log(
                    org_id=org_id,
                    conn_id=connection_id or "legacy",
                    user_id=user_id,
                    nl_query=f"insight:{insight_type}",
                    generated_sql=sql,
                    row_count_returned=len(data) if data else 0,
                    execution_ms=t_exec_ms,
                    was_blocked=False,
                    block_reason=None,
                    client_ip=None,
                )
            except Exception as exc:
                logger.warning("Insight audit log failed: %s", exc)

        if exec_error:
            return _error_result(
                insight_id, insight_type, generated_at, exec_error, t_start,
            )

        # ── Narrate ───────────────────────────────────────────────────────────
        narrative: Optional[str] = None
        key_metrics: Optional[Dict[str, Any]] = None

        if data is not None:
            key_metrics = _extract_key_metrics(insight_type, data)
            if format in ("narrative", "table"):
                narrative = await self._narrate(insight_type, data, key_metrics)

        return {
            "insight_id": insight_id,
            "insight_type": insight_type,
            "narrative": narrative,
            "key_metrics": key_metrics,
            "generated_at": generated_at,
            "execution_ms": t_exec_ms,
        }

    async def _execute_via_manager(
        self,
        sql: str,
        conn_row: Dict[str, Any],
        org_id: str,
        db_type: str,
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        conn_id = str(conn_row["id"])
        rows: List[Dict[str, Any]] = []
        try:
            async with self._mgr.get_connection(conn_id, conn_row, org_id) as (conn, _):
                if db_type == "mysql":
                    async with conn.cursor() as cur:
                        await cur.execute(sql)
                        cols = [d[0] for d in cur.description] if cur.description else []
                        for row in (await cur.fetchall() or []):
                            rows.append(dict(zip(cols, row)))
                else:
                    records = await conn.fetch(sql)
                    for rec in records:
                        rows.append(dict(rec))
            return rows, None
        except Exception as exc:
            return None, str(exc)

    async def _execute_legacy(
        self, sql: str
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        """Execute via the legacy database_service (HIP MySQL)."""
        try:
            from app.services.database_service import database_service
            if not database_service.pool:
                return None, "Legacy database pool not available"
            rows = await database_service.execute_query(sql)
            return rows if isinstance(rows, list) else [], None
        except Exception as exc:
            logger.warning("Legacy insight execution failed: %s", exc)
            return None, str(exc)

    async def _narrate(
        self,
        insight_type: str,
        data: List[Dict[str, Any]],
        key_metrics: Optional[Dict[str, Any]],
    ) -> str:
        label = _INSIGHT_LABELS.get(insight_type, insight_type)
        sample = data[:20]
        data_preview = json.dumps(sample, default=str)
        metrics_str = json.dumps(key_metrics, default=str) if key_metrics else "N/A"

        prompt = (
            f"Insight type: {label}\n"
            f"Key metrics: {metrics_str}\n"
            f"Data sample (up to 20 rows):\n{data_preview}\n\n"
            "Write a concise 150-250 word narrative for a health administrator. "
            "Highlight key trends, anomalies, and actionable recommendations. "
            "Be specific with numbers from the data. Do not fabricate data."
        )

        try:
            narrative = await groq_client.generate(
                prompt=prompt,
                system_prompt=(
                    "You are a healthcare analytics expert writing executive briefings. "
                    "Be concise, data-driven, and highlight what matters most."
                ),
                temperature=0.3,
                max_tokens=400,
            )
            return _redact_pii(narrative)
        except Exception as exc:
            logger.warning("Insight narration failed: %s", exc)
            return f"{label}: {len(data)} record(s) returned."


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_key_metrics(insight_type: str, data: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Extract summary metrics from the raw data rows."""
    if not data:
        return {}

    if insight_type == "monthly_summary" and data:
        row = data[0]
        return {
            "total_claims": row.get("total_claims"),
            "approved": row.get("approved"),
            "rejected": row.get("rejected"),
            "approval_rate_pct": row.get("approval_rate_pct"),
            "total_disbursed": row.get("total_disbursed"),
        }

    if insight_type == "top_diagnoses":
        top = data[:3]
        return {
            "top_diagnoses": [
                {"code": r.get("diagnosis_code"), "count": r.get("frequency")}
                for r in top
            ],
            "total_distinct_codes": len(data),
        }

    if insight_type == "claims_trend":
        amounts = [float(r.get("total_amount") or 0) for r in data]
        counts = [int(r.get("claims_count") or 0) for r in data]
        return {
            "months_covered": len(data),
            "total_claims": sum(counts),
            "total_disbursed": sum(amounts),
            "avg_monthly_claims": round(sum(counts) / len(counts), 1) if counts else 0,
        }

    if insight_type == "facility_performance":
        top3 = [
            {"name": r.get("facility_name"), "approval_rate": r.get("approval_rate_pct")}
            for r in data[:3]
        ]
        return {
            "total_facilities": len(data),
            "top_performers": top3,
        }

    if insight_type == "anomaly_detection":
        amounts = [float(r.get("amount") or 0) for r in data]
        return {
            "anomalous_claims": len(data),
            "highest_amount": max(amounts) if amounts else 0,
            "avg_anomalous_amount": round(sum(amounts) / len(amounts), 2) if amounts else 0,
        }

    return {"rows": len(data)}


def _error_result(
    insight_id: str,
    insight_type: str,
    generated_at: datetime,
    error: str,
    t_start: float,
) -> Dict[str, Any]:
    return {
        "insight_id": insight_id,
        "insight_type": insight_type,
        "narrative": None,
        "key_metrics": None,
        "generated_at": generated_at,
        "execution_ms": int((time.monotonic() - t_start) * 1000),
        "error": error,
    }
