"""
Morning briefing automation.
Generates daily per-state health analytics insights and delivers via Telegram.
Scheduled at 08:00 WAT (Africa/Lagos) daily for all 9 states.
"""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional

import yaml
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz

from app.core.config import settings

logger = logging.getLogger("hiva.briefing")


@dataclass
class Briefing:
    """Generated morning briefing for a state."""
    state_code: str
    state_name: str
    generated_at: str
    narrative: str
    anomalies: List[Dict[str, Any]] = field(default_factory=list)
    trends: List[Dict[str, Any]] = field(default_factory=list)
    yesterday_snapshot: Dict[str, Any] = field(default_factory=dict)
    recommended_actions: List[str] = field(default_factory=list)
    delivery_status: Optional[str] = None


class MorningBriefingGenerator:
    """
    Collects yesterday's data, detects anomalies/trends, generates narrative.

    Failure modes handled:
    - Database unavailable: briefing reports "data unavailable" (no crash)
    - Groq unavailable: falls back to template-based narrative
    - Telegram unavailable: logs warning, briefing still generated
    - State config missing: skips state, logs error
    """

    BRIEFING_QUERIES = {
        "total_claims_yesterday": (
            "SELECT COUNT(DISTINCT c.id) AS total_claims "
            "FROM claims c "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%' "
            "AND DATE(c.created_at) = DATE(NOW() - INTERVAL 1 DAY)"
        ),
        "claims_by_status_yesterday": (
            "SELECT c.status, COUNT(DISTINCT c.id) AS claim_count "
            "FROM claims c "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%' "
            "AND DATE(c.created_at) = DATE(NOW() - INTERVAL 1 DAY) "
            "GROUP BY c.status"
        ),
        "total_claims_7day": (
            "SELECT DATE(c.created_at) AS claim_date, COUNT(DISTINCT c.id) AS daily_count "
            "FROM claims c "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%' "
            "AND c.created_at >= DATE(NOW() - INTERVAL 7 DAY) "
            "GROUP BY DATE(c.created_at) "
            "ORDER BY claim_date"
        ),
    }

    def __init__(self):
        self._config = self._load_config()

    def _load_config(self) -> Dict[str, Any]:
        config_path = Path(__file__).parent.parent.parent / "config" / "briefing.yaml"
        try:
            with open(config_path, "r") as f:
                raw = yaml.safe_load(f)
            return raw.get("briefing", {})
        except Exception as e:
            logger.error("Failed to load briefing config: %s", e)
            return {}

    async def generate_for_state(self, state_code: str) -> Briefing:
        """Collect data, run analytics, generate narrative for one state."""
        from app.core.state_config import state_config_manager
        state = state_config_manager.get_state(state_code)
        if not state:
            raise ValueError(f"Unknown state code: {state_code}")

        now = datetime.now(timezone.utc)
        briefing = Briefing(
            state_code=state.code,
            state_name=state.name,
            generated_at=now.isoformat(),
            narrative="",
        )

        # Collect metrics
        metrics = await self._collect_metrics(state.db_filter)

        # Run analytics
        briefing.yesterday_snapshot = metrics.get("snapshot", {})
        briefing.anomalies = metrics.get("anomalies", [])
        briefing.trends = metrics.get("trends", [])

        # Generate recommended actions
        briefing.recommended_actions = self._generate_actions(briefing)

        # Generate narrative
        briefing.narrative = await self._generate_narrative(briefing, state.name)

        return briefing

    async def _collect_metrics(self, db_filter: str) -> Dict[str, Any]:
        """Run parallel queries for yesterday's snapshot and 7-day trends."""
        from app.services.database_service import database_service

        if not database_service.pool:
            return {"snapshot": {"error": "Database unavailable"}, "anomalies": [], "trends": []}

        results: Dict[str, Any] = {"snapshot": {}, "anomalies": [], "trends": []}

        # Run queries in parallel
        queries = {
            name: sql.format(db_filter=db_filter)
            for name, sql in self.BRIEFING_QUERIES.items()
        }

        tasks = {}
        for name, sql in queries.items():
            tasks[name] = asyncio.create_task(
                self._safe_query(database_service, sql)
            )

        for name, task in tasks.items():
            try:
                data = await task
                if name == "total_claims_yesterday" and data:
                    results["snapshot"]["total_claims_yesterday"] = data[0].get("total_claims", 0)
                elif name == "claims_by_status_yesterday" and data:
                    results["snapshot"]["by_status"] = data
                elif name == "total_claims_7day" and data:
                    # Run trend analysis
                    from app.core.analytics_engine import analytics_engine
                    analytics = analytics_engine.analyze(data)
                    results["trends"] = [
                        {"column": t.column, "direction": t.direction, "slope": t.slope}
                        for t in analytics.trends
                    ]
                    results["anomalies"] = [
                        {"column": a.column, "value": a.value, "description": a.description}
                        for a in analytics.anomalies
                    ]
            except Exception as e:
                logger.warning("Briefing query '%s' failed: %s", name, e)

        return results

    async def _safe_query(self, db_service, sql: str) -> List[Dict[str, Any]]:
        """Execute query with error handling."""
        try:
            return await db_service.execute_query(sql)
        except Exception as e:
            logger.warning("Briefing query failed: %s", e)
            return []

    async def _generate_narrative(self, briefing: Briefing, state_name: str) -> str:
        """Generate narrative via Groq, fallback to template."""
        # Try Groq
        try:
            from app.core.groq_state_manager import get_state_groq_manager
            manager = get_state_groq_manager()
            if manager and manager.is_initialized:
                client = manager.get_client(briefing.state_code)
                prompt = self._build_narrative_prompt(briefing, state_name)
                return await client.generate(
                    prompt=prompt,
                    system_prompt=(
                        f"You are a healthcare analytics briefing generator for {state_name}. "
                        f"Generate a concise daily briefing. Use only the data provided."
                    ),
                    temperature=0.3,
                    max_tokens=800,
                )
        except Exception as e:
            logger.warning("Groq narrative generation failed: %s", e)

        # Fallback: template
        return self._template_narrative(briefing, state_name)

    def _build_narrative_prompt(self, briefing: Briefing, state_name: str) -> str:
        snapshot = briefing.yesterday_snapshot
        total = snapshot.get("total_claims_yesterday", "N/A")
        by_status = snapshot.get("by_status", [])

        trend_lines = ""
        for t in briefing.trends[:3]:
            trend_lines += f"- {t['column']}: {t['direction']} (slope={t['slope']})\n"

        anomaly_lines = ""
        for a in briefing.anomalies[:3]:
            anomaly_lines += f"- {a['description']}\n"

        actions = "\n".join(f"- {a}" for a in briefing.recommended_actions[:3])

        return (
            f"Generate a morning briefing for {state_name}.\n\n"
            f"Yesterday's claims: {total}\n"
            f"Status breakdown: {by_status}\n\n"
            f"Trends (7-day):\n{trend_lines or 'None detected'}\n"
            f"Anomalies:\n{anomaly_lines or 'None detected'}\n"
            f"Recommended actions:\n{actions or 'None'}\n\n"
            f"Format as: Summary -> Key Metrics -> Trends -> Actions. Under 300 words."
        )

    def _template_narrative(self, briefing: Briefing, state_name: str) -> str:
        """Template-based fallback when Groq is unavailable."""
        snapshot = briefing.yesterday_snapshot
        total = snapshot.get("total_claims_yesterday", "N/A")
        lines = [
            f"**Daily Briefing: {state_name}**",
            f"Date: {briefing.generated_at[:10]}",
            "",
            f"**Yesterday's Claims:** {total}",
        ]

        if briefing.trends:
            lines.append("\n**Trends (7-day):**")
            for t in briefing.trends[:3]:
                lines.append(f"  - {t['column']}: {t['direction']}")

        if briefing.anomalies:
            lines.append("\n**Anomalies:**")
            for a in briefing.anomalies[:3]:
                lines.append(f"  - {a['description']}")

        if briefing.recommended_actions:
            lines.append("\n**Recommended Actions:**")
            for action in briefing.recommended_actions[:3]:
                lines.append(f"  - {action}")

        return "\n".join(lines)

    def _generate_actions(self, briefing: Briefing) -> List[str]:
        """Generate recommended actions based on data."""
        actions = []
        snapshot = briefing.yesterday_snapshot
        total = snapshot.get("total_claims_yesterday")

        if total is not None and total == 0:
            actions.append("No claims yesterday — verify data pipeline and provider submissions")

        for a in briefing.anomalies[:2]:
            actions.append(f"Investigate anomaly: {a.get('description', 'unknown')}")

        for t in briefing.trends:
            if t.get("direction") == "decreasing":
                actions.append(f"Review declining {t['column']} — potential service disruption")

        if not actions:
            actions.append("No immediate action required — metrics within normal range")

        return actions


class BriefingScheduler:
    """
    APScheduler-based daily briefing scheduler.
    Runs at 08:00 WAT (Africa/Lagos) for all 9 states with stagger.

    Failure modes handled:
    - Scheduler start failure: logs error, service continues without briefings
    - Single state failure: logs error, continues with remaining states
    - Telegram down: briefing generated but delivery fails silently
    """

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self._generator = MorningBriefingGenerator()
        self._config = self._generator._config
        self._last_run: Optional[str] = None

    def schedule_for_all_states(
        self,
        hour: Optional[int] = None,
        minute: Optional[int] = None,
    ):
        """Schedule daily briefing at configured time (default 08:00 WAT)."""
        tz_name = self._config.get("timezone", settings.BRIEFING_TIMEZONE)
        tz = pytz.timezone(tz_name)
        h = hour if hour is not None else settings.BRIEFING_HOUR
        m = minute if minute is not None else settings.BRIEFING_MINUTE

        self.scheduler.add_job(
            self._run_all_briefings,
            CronTrigger(hour=h, minute=m, timezone=tz),
            id="morning_briefing",
            replace_existing=True,
            name=f"Morning Briefing (all states) at {h:02d}:{m:02d} {tz_name}",
        )
        logger.info(
            "Briefing scheduled: %02d:%02d %s for %d states",
            h, m, tz_name,
            len(self._config.get("states", [])),
        )

        # Clinical intelligence reports — wired into the same scheduler
        self.schedule_clinical_reports()

    def schedule_clinical_reports(self):
        """
        Add clinical intelligence report jobs to the existing scheduler.

        - Daily clinical flash   : 07:00 WAT every day
        - Weekly clinical summary: 08:00 WAT every Monday

        Both jobs are idempotent (skip if already sent today/this week).
        """
        tz_name = self._config.get("timezone", settings.BRIEFING_TIMEZONE)
        tz = pytz.timezone(tz_name)

        self.scheduler.add_job(
            self._run_clinical_daily_flash,
            CronTrigger(hour=7, minute=0, timezone=tz),
            id="clinical_daily_flash",
            replace_existing=True,
            name="Clinical Daily Flash at 07:00 WAT",
        )
        self.scheduler.add_job(
            self._run_clinical_weekly_summary,
            CronTrigger(day_of_week="mon", hour=8, minute=0, timezone=tz),
            id="clinical_weekly_summary",
            replace_existing=True,
            name="Clinical Weekly Summary at 08:00 WAT (Monday)",
        )
        logger.info(
            "Clinical report jobs scheduled: daily flash 07:00 WAT, "
            "weekly summary 08:00 WAT Monday (%s)",
            tz_name,
        )

    def start(self):
        """Start the scheduler."""
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("Briefing scheduler started")

    def shutdown(self):
        """Shut down gracefully."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("Briefing scheduler shut down")

    async def _run_all_briefings(self):
        """Generate and deliver briefings for all configured states."""
        states = self._config.get("states", [])
        stagger = self._config.get("stagger_seconds", 10)
        self._last_run = datetime.now(timezone.utc).isoformat()

        logger.info("Starting morning briefings for %d states", len(states))

        for state_code in states:
            try:
                await self._send_briefing(state_code)
            except Exception as e:
                logger.error("Briefing failed for state '%s': %s", state_code, e)

            if stagger > 0:
                await asyncio.sleep(stagger)

        logger.info("Morning briefings completed")

    async def _send_briefing(self, state_code: str):
        """Generate briefing and deliver via Telegram."""
        briefing = await self._generator.generate_for_state(state_code)

        # Truncate to Telegram limit
        max_len = self._config.get("content", {}).get("max_length", 4000)
        narrative = briefing.narrative[:max_len]

        # Deliver via Telegram
        try:
            from app.core.telegram_alerts import get_telegram_manager
            manager = get_telegram_manager()
            if manager:
                msg_id = await manager.send_briefing(state_code, narrative)
                briefing.delivery_status = "delivered" if msg_id else "delivery_failed"
                logger.info(
                    "Briefing delivered: state=%s msg_id=%s",
                    state_code, msg_id,
                )
            else:
                briefing.delivery_status = "telegram_not_initialized"
                logger.warning("Briefing generated but Telegram not available for '%s'", state_code)
        except Exception as e:
            briefing.delivery_status = f"error: {e}"
            logger.error("Briefing delivery failed for '%s': %s", state_code, e)

    async def _run_clinical_daily_flash(self):
        """
        Generate the daily clinical flash and deliver via Telegram.
        Idempotent — skips if a report for yesterday was already sent today.
        """
        from datetime import date, timedelta
        report_date = (date.today() - timedelta(days=1)).isoformat()

        try:
            from app.services.clinical_reporting import (
                check_already_sent,
                generate_daily_flash,
                mark_sent,
            )

            if await check_already_sent("daily_flash", report_date):
                logger.info("Clinical daily flash already sent for %s — skipping", report_date)
                return

            content = await generate_daily_flash(report_date)
            delivery_status = "generated"

            try:
                from app.core.telegram_alerts import get_telegram_manager
                manager = get_telegram_manager()
                if manager:
                    msg_id = await manager.send_briefing("clinical", content)
                    delivery_status = "delivered" if msg_id else "delivery_failed"
                    logger.info("Clinical daily flash delivered: date=%s msg_id=%s", report_date, msg_id)
                else:
                    delivery_status = "telegram_unavailable"
                    logger.warning("Clinical daily flash generated but Telegram not available")
            except Exception as exc:
                delivery_status = f"error: {exc}"
                logger.error("Clinical daily flash delivery failed: %s", exc)

            await mark_sent("daily_flash", report_date, content, delivery_status)

        except Exception as exc:
            logger.error("Clinical daily flash job failed: %s", exc)

    async def _run_clinical_weekly_summary(self):
        """
        Generate the weekly clinical summary and deliver via Telegram.
        Idempotent — keyed on the Monday date of the current week.
        """
        from datetime import date, timedelta
        today = date.today()
        # Key on Monday of current week so re-runs on the same Monday are skipped
        week_start = (today - timedelta(days=today.weekday())).isoformat()

        try:
            from app.services.clinical_reporting import (
                check_already_sent,
                generate_weekly_summary,
                mark_sent,
            )

            if await check_already_sent("weekly_summary", week_start):
                logger.info("Clinical weekly summary already sent for week %s — skipping", week_start)
                return

            content = await generate_weekly_summary()
            delivery_status = "generated"

            try:
                from app.core.telegram_alerts import get_telegram_manager
                manager = get_telegram_manager()
                if manager:
                    msg_id = await manager.send_briefing("clinical_weekly", content)
                    delivery_status = "delivered" if msg_id else "delivery_failed"
                    logger.info("Clinical weekly summary delivered: week=%s msg_id=%s", week_start, msg_id)
                else:
                    delivery_status = "telegram_unavailable"
                    logger.warning("Clinical weekly summary generated but Telegram not available")
            except Exception as exc:
                delivery_status = f"error: {exc}"
                logger.error("Clinical weekly summary delivery failed: %s", exc)

            await mark_sent("weekly_summary", week_start, content, delivery_status)

        except Exception as exc:
            logger.error("Clinical weekly summary job failed: %s", exc)

    async def trigger_now(self, state_code: str) -> Briefing:
        """Manually trigger a briefing for a single state (for testing/API)."""
        return await self._generator.generate_for_state(state_code)

    @property
    def is_running(self) -> bool:
        return self.scheduler.running

    @property
    def last_run(self) -> Optional[str]:
        return self._last_run


# Module-level singleton
_briefing_scheduler: Optional[BriefingScheduler] = None


def get_briefing_scheduler() -> Optional[BriefingScheduler]:
    return _briefing_scheduler


def initialize_briefing() -> BriefingScheduler:
    """Initialize and start the briefing scheduler."""
    global _briefing_scheduler
    _briefing_scheduler = BriefingScheduler()
    _briefing_scheduler.schedule_for_all_states()
    _briefing_scheduler.start()
    return _briefing_scheduler
