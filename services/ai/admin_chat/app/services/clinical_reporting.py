"""
Clinical intelligence reporting module.

Query functions (HIP MySQL via database_service):
  query_daily_clinical_stats(date)     → dict   — queries by type, voice%, referrals,
                                                   top-5 conditions, active facility count
  query_clinical_anomalies(date)       → dict   — condition spikes (>2× 7-day avg),
                                                   facilities silent >48 h
  query_weekly_clinical_trend()        → dict   — current vs prior week comparison

Report generators:
  generate_daily_flash(date)           → str    — <1000 chars, template-based, highlights anomalies
  generate_weekly_summary()            → str    — <400 words, 3-paragraph LLM briefing (Groq)

Idempotency (platform PostgreSQL):
  ensure_log_table()                   — creates clinical_report_log if absent
  check_already_sent(type, date)       → bool
  mark_sent(type, date, content, status)

All functions are safe to call when the database is unavailable — they return empty
structures rather than raising.
"""

import asyncio
import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.clinical_reporting")


# ── MySQL helpers ──────────────────────────────────────────────────────────────

async def _safe_query(sql: str, params: Optional[List[Any]] = None) -> List[Dict[str, Any]]:
    """Execute a SELECT against HIP MySQL via database_service. Never raises."""
    try:
        from app.services.database_service import database_service
        if not database_service.pool:
            return []
        return await database_service.execute_query(sql, params)
    except Exception as exc:
        logger.warning("Clinical query failed: %s", exc)
        return []


# ── Core query functions ───────────────────────────────────────────────────────

async def query_daily_clinical_stats(report_date: Optional[str] = None) -> Dict[str, Any]:
    """
    Return a stats dict for the given date (default: yesterday).

    Keys:
        date, total_queries, queries_by_type, voice_count, voice_pct,
        referral_count, top_conditions, active_facilities
    """
    if report_date is None:
        report_date = (date.today() - timedelta(days=1)).isoformat()

    stats: Dict[str, Any] = {
        "date": report_date,
        "queries_by_type": [],
        "total_queries": 0,
        "voice_count": 0,
        "voice_pct": 0.0,
        "referral_count": 0,
        "top_conditions": [],
        "active_facilities": 0,
    }

    # -- Queries by type ---------------------------------------------------------
    rows = await _safe_query(
        "SELECT query_type, COUNT(*) AS cnt "
        "FROM consultation_logs "
        "WHERE DATE(created_at) = %s "
        "GROUP BY query_type "
        "ORDER BY cnt DESC",
        [report_date],
    )
    stats["queries_by_type"] = rows
    stats["total_queries"] = sum(int(r.get("cnt") or 0) for r in rows)

    # -- Voice vs other channels -------------------------------------------------
    rows = await _safe_query(
        "SELECT "
        "  COUNT(*) AS total, "
        "  SUM(CASE WHEN channel = 'voice' THEN 1 ELSE 0 END) AS voice_count "
        "FROM consultation_logs "
        "WHERE DATE(created_at) = %s",
        [report_date],
    )
    if rows:
        total = int(rows[0].get("total") or 0)
        voice = int(rows[0].get("voice_count") or 0)
        # Use channel query total if query_type query returned nothing
        if not stats["total_queries"]:
            stats["total_queries"] = total
        stats["voice_count"] = voice
        stats["voice_pct"] = round(voice / total * 100, 1) if total else 0.0

    # -- Referral flags ----------------------------------------------------------
    rows = await _safe_query(
        "SELECT COUNT(*) AS referral_count "
        "FROM consultation_logs "
        "WHERE DATE(created_at) = %s AND is_referred = 1",
        [report_date],
    )
    if rows:
        stats["referral_count"] = int(rows[0].get("referral_count") or 0)

    # -- Top 5 conditions --------------------------------------------------------
    rows = await _safe_query(
        "SELECT condition_name, COUNT(*) AS frequency "
        "FROM consultation_logs "
        "WHERE DATE(created_at) = %s AND condition_name IS NOT NULL "
        "GROUP BY condition_name "
        "ORDER BY frequency DESC "
        "LIMIT 5",
        [report_date],
    )
    stats["top_conditions"] = rows

    # -- Active facility count ---------------------------------------------------
    rows = await _safe_query(
        "SELECT COUNT(DISTINCT facility_id) AS active_facilities "
        "FROM consultation_logs "
        "WHERE DATE(created_at) = %s",
        [report_date],
    )
    if rows:
        stats["active_facilities"] = int(rows[0].get("active_facilities") or 0)

    return stats


async def query_clinical_anomalies(report_date: Optional[str] = None) -> Dict[str, Any]:
    """
    Return anomalies for the given date (default: yesterday).

    Keys:
        date, condition_spikes (count > 2× 7-day avg), silent_facilities (>48 h quiet)
    """
    if report_date is None:
        report_date = (date.today() - timedelta(days=1)).isoformat()

    anomalies: Dict[str, Any] = {
        "date": report_date,
        "condition_spikes": [],
        "silent_facilities": [],
    }

    # -- Condition spikes: today count > 2× rolling 7-day average ---------------
    rows = await _safe_query(
        "SELECT "
        "  today.condition_name, "
        "  today.daily_count, "
        "  IFNULL(hist.avg_7day, 0) AS avg_7day "
        "FROM ( "
        "  SELECT condition_name, COUNT(*) AS daily_count "
        "  FROM consultation_logs "
        "  WHERE DATE(created_at) = %s AND condition_name IS NOT NULL "
        "  GROUP BY condition_name "
        ") today "
        "LEFT JOIN ( "
        "  SELECT condition_name, AVG(daily_cnt) AS avg_7day "
        "  FROM ( "
        "    SELECT condition_name, DATE(created_at) AS d, COUNT(*) AS daily_cnt "
        "    FROM consultation_logs "
        "    WHERE DATE(created_at) BETWEEN DATE(%s) - INTERVAL 7 DAY "
        "                                AND DATE(%s) - INTERVAL 1 DAY "
        "      AND condition_name IS NOT NULL "
        "    GROUP BY condition_name, DATE(created_at) "
        "  ) daily_hist "
        "  GROUP BY condition_name "
        ") hist USING (condition_name) "
        "WHERE today.daily_count > 2 * IFNULL(hist.avg_7day, 0) "
        "  AND IFNULL(hist.avg_7day, 0) > 0 "
        "ORDER BY today.daily_count DESC",
        [report_date, report_date, report_date],
    )
    anomalies["condition_spikes"] = rows

    # -- Facilities silent > 48 h ------------------------------------------------
    rows = await _safe_query(
        "SELECT f.id, f.name, MAX(cl.created_at) AS last_activity "
        "FROM facilities f "
        "LEFT JOIN consultation_logs cl ON cl.facility_id = f.id "
        "GROUP BY f.id, f.name "
        "HAVING last_activity < NOW() - INTERVAL 48 HOUR "
        "   OR last_activity IS NULL "
        "ORDER BY last_activity ASC "
        "LIMIT 20",
    )
    anomalies["silent_facilities"] = rows

    return anomalies


async def query_weekly_clinical_trend() -> Dict[str, Any]:
    """
    Week-over-week comparison: total queries, voice%, referrals, active facilities.
    Current 7 days vs prior 7 days. Includes % change for each metric.
    """
    trend: Dict[str, Any] = {
        "current_week": {},
        "prior_week": {},
        "changes": {},
    }

    rows = await _safe_query(
        "SELECT "
        "  CASE "
        "    WHEN DATE(created_at) >= DATE(NOW()) - INTERVAL 7 DAY THEN 'current' "
        "    ELSE 'prior' "
        "  END AS week, "
        "  COUNT(*) AS total_queries, "
        "  SUM(CASE WHEN channel = 'voice' THEN 1 ELSE 0 END) AS voice_count, "
        "  SUM(CASE WHEN is_referred = 1 THEN 1 ELSE 0 END) AS referrals, "
        "  COUNT(DISTINCT facility_id) AS active_facilities "
        "FROM consultation_logs "
        "WHERE DATE(created_at) >= DATE(NOW()) - INTERVAL 14 DAY "
        "GROUP BY week",
    )

    for row in rows:
        wk = row.get("week")
        if wk not in ("current", "prior"):
            continue
        total = int(row.get("total_queries") or 0)
        voice = int(row.get("voice_count") or 0)
        trend[f"{wk}_week"] = {
            "total_queries":     total,
            "voice_count":       voice,
            "voice_pct":         round(voice / total * 100, 1) if total else 0.0,
            "referrals":         int(row.get("referrals") or 0),
            "active_facilities": int(row.get("active_facilities") or 0),
        }

    cur = trend["current_week"]
    pri = trend["prior_week"]
    if cur and pri:
        for key in ("total_queries", "voice_pct", "referrals", "active_facilities"):
            c_val = cur.get(key, 0)
            p_val = pri.get(key, 0)
            trend["changes"][key] = (
                round((c_val - p_val) / p_val * 100, 1) if p_val else None
            )

    return trend


# ── Report generators ──────────────────────────────────────────────────────────

async def generate_daily_flash(report_date: Optional[str] = None) -> str:
    """
    Assemble stats + anomalies into a scannable text flash under 1,000 characters.
    Anomalies are highlighted. Pure template — no LLM call.
    """
    if report_date is None:
        report_date = (date.today() - timedelta(days=1)).isoformat()

    stats, anomalies = await asyncio.gather(
        query_daily_clinical_stats(report_date),
        query_clinical_anomalies(report_date),
    )

    lines = [
        f"DAILY CLINICAL FLASH — {report_date}",
        (
            f"Queries: {stats['total_queries']}  "
            f"Voice: {stats['voice_pct']}%  "
            f"Referrals: {stats['referral_count']}  "
            f"Facilities: {stats['active_facilities']}"
        ),
    ]

    # Top conditions
    top = stats.get("top_conditions", [])
    if top:
        cond_str = ", ".join(
            f"{r.get('condition_name', '?')}({r.get('frequency', 0)})"
            for r in top[:5]
        )
        lines.append(f"Top conditions: {cond_str}")

    # Query type breakdown (top 3)
    qbt = stats.get("queries_by_type", [])
    if qbt:
        type_str = ", ".join(
            f"{r.get('query_type', '?')}:{r.get('cnt', 0)}"
            for r in qbt[:3]
        )
        lines.append(f"By type: {type_str}")

    # Anomalies
    spikes = anomalies.get("condition_spikes", [])
    silent = anomalies.get("silent_facilities", [])

    if spikes:
        lines.append("*** SPIKES ***")
        for s in spikes[:3]:
            avg = round(float(s.get("avg_7day") or 0), 1)
            lines.append(
                f"  {s.get('condition_name', '?')}: "
                f"{s.get('daily_count', 0)} today vs {avg} 7d-avg"
            )

    if silent:
        lines.append(f"SILENT ({len(silent)} facility/ies >48h):")
        for f_row in silent[:2]:
            label = f_row.get("name") or str(f_row.get("id", "unknown"))
            last = f_row.get("last_activity") or "never"
            lines.append(f"  {label} — last: {str(last)[:16]}")

    if not spikes and not silent:
        lines.append("No anomalies detected.")

    report = "\n".join(lines)
    if len(report) > 1000:
        report = report[:997] + "..."
    return report


async def generate_weekly_summary() -> str:
    """
    Three-paragraph clinical intelligence briefing via Groq (llama-3.1-8b-instant).
    Paragraphs: (1) what happened, (2) what is concerning, (3) what to do.
    Under 400 words. Falls back to template if LLM is unavailable.
    """
    trend = await query_weekly_clinical_trend()

    cur     = trend.get("current_week", {})
    pri     = trend.get("prior_week", {})
    changes = trend.get("changes", {})

    prompt = (
        "You are a Nigerian healthcare analytics AI. "
        "Write a concise 3-paragraph clinical intelligence briefing based on the data below.\n\n"
        f"Current week metrics: {cur}\n"
        f"Prior week metrics:   {pri}\n"
        f"Week-over-week changes (%): {changes}\n\n"
        "Paragraph 1 — What happened: factual summary of query volume, channels, referrals.\n"
        "Paragraph 2 — What is concerning: flag drops, spikes, or missing data.\n"
        "Paragraph 3 — What to do: exactly 3 specific, actionable recommendations.\n"
        "Be direct and clinical. Under 400 words. Plain paragraphs only, no headers or bullets."
    )

    try:
        text = await _call_groq(prompt)
        if text:
            return text
    except Exception as exc:
        logger.warning("Groq weekly summary failed (%s) — using template", exc)

    return _weekly_template(cur, pri, changes)


async def _call_groq(prompt: str) -> Optional[str]:
    """
    Call Groq API with llama-3.1-8b-instant (cheapest available model).
    Tries groq library first, falls back to httpx. Returns text or raises.
    """
    api_key = os.getenv("GROQ_API_KEY", "")
    if not api_key:
        try:
            from app.core.config import settings as _s
            api_key = getattr(_s, "GROQ_API_KEY", "")
        except Exception:
            pass
    if not api_key:
        raise RuntimeError("GROQ_API_KEY not configured")

    messages = [
        {
            "role": "system",
            "content": "You are a concise Nigerian healthcare analytics briefing assistant.",
        },
        {"role": "user", "content": prompt},
    ]

    # Prefer the groq SDK
    try:
        import groq as _groq_lib  # type: ignore
        client = _groq_lib.AsyncGroq(api_key=api_key, timeout=30.0)
        resp = await client.chat.completions.create(
            model="llama-3.1-8b-instant",
            messages=messages,
            temperature=0.3,
            max_tokens=600,
        )
        return resp.choices[0].message.content.strip()
    except ImportError:
        pass  # fall through to httpx

    import httpx
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "llama-3.1-8b-instant",
                "messages": messages,
                "temperature": 0.3,
                "max_tokens": 600,
            },
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()


def _weekly_template(
    cur: Dict[str, Any],
    pri: Dict[str, Any],
    changes: Dict[str, Any],
) -> str:
    """Template fallback for weekly summary when Groq is unavailable."""

    def fmt(v: Optional[float]) -> str:
        if v is None:
            return "N/A"
        return f"+{v}%" if v >= 0 else f"{v}%"

    q_chg = changes.get("total_queries")
    v_chg = changes.get("voice_pct")
    r_chg = changes.get("referrals")
    f_chg = changes.get("active_facilities")

    para1 = (
        f"This week recorded {cur.get('total_queries', 0)} clinical queries "
        f"({fmt(q_chg)} vs last week). Voice channel accounted for "
        f"{cur.get('voice_pct', 0)}% of interactions ({fmt(v_chg)} change). "
        f"{cur.get('active_facilities', 0)} facilities were active ({fmt(f_chg)} change)."
    )
    para2 = (
        f"Referrals this week: {cur.get('referrals', 0)} ({fmt(r_chg)} change). "
        "Review any conditions showing frequency above historical averages. "
        "Facilities with declining activity warrant follow-up to rule out pipeline gaps."
    )
    para3 = (
        "Recommended actions: (1) Follow up directly with facilities showing the steepest "
        "activity decline. (2) Review referral patterns for quality-of-care signals. "
        "(3) Validate data pipeline completeness for this reporting period before "
        "distributing this summary externally."
    )
    return f"{para1}\n\n{para2}\n\n{para3}"


# ── Idempotency (platform PostgreSQL) ─────────────────────────────────────────

_LOG_TABLE = "clinical_report_log"

_CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {_LOG_TABLE} (
    id              SERIAL       PRIMARY KEY,
    report_type     VARCHAR(30)  NOT NULL,
    report_date     DATE         NOT NULL,
    content         TEXT,
    sent_at         TIMESTAMPTZ  DEFAULT NOW(),
    delivery_status VARCHAR(50),
    UNIQUE (report_type, report_date)
)
"""


async def ensure_log_table() -> None:
    """Create the idempotency table in platform PostgreSQL if it does not exist. Never raises."""
    try:
        from app.core.platform_db import get_platform_db, is_platform_db_available
        if not is_platform_db_available():
            logger.debug("Platform DB not available — skipping clinical_report_log creation")
            return
        pool = get_platform_db()
        async with pool.acquire() as conn:
            await conn.execute(_CREATE_TABLE_SQL)
        logger.info("clinical_report_log table ensured")
    except Exception as exc:
        logger.warning("ensure_log_table failed: %s", exc)


async def check_already_sent(report_type: str, report_date: str) -> bool:
    """Return True if this report type was already sent on report_date."""
    try:
        from app.core.platform_db import get_platform_db, is_platform_db_available
        if not is_platform_db_available():
            return False
        pool = get_platform_db()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT 1 FROM {_LOG_TABLE} "
                "WHERE report_type = $1 AND report_date = $2::date",
                report_type,
                report_date,
            )
            return row is not None
    except Exception as exc:
        logger.warning("check_already_sent failed (%s) — treating as not sent", exc)
        return False


async def mark_sent(
    report_type: str,
    report_date: str,
    content: str,
    delivery_status: str = "delivered",
) -> None:
    """Record a sent report. Silently ignores duplicate-key violations."""
    try:
        from app.core.platform_db import get_platform_db, is_platform_db_available
        if not is_platform_db_available():
            return
        pool = get_platform_db()
        async with pool.acquire() as conn:
            await conn.execute(
                f"INSERT INTO {_LOG_TABLE} "
                "(report_type, report_date, content, delivery_status) "
                "VALUES ($1, $2::date, $3, $4) "
                "ON CONFLICT (report_type, report_date) DO NOTHING",
                report_type,
                report_date,
                content,
                delivery_status,
            )
    except Exception as exc:
        logger.warning("mark_sent failed: %s", exc)
