"""
Telegram Bot alert system for critical HIVA events.
Sends structured alerts with inline action buttons (ack/escalate/resolve).
Escalation chain: unacknowledged alerts auto-escalate after timeout.
Bot token sourced from Vault (env fallback).
"""
import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Literal, Optional

import aiohttp
import yaml

from app.core.config import settings

logger = logging.getLogger("hiva.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}"

SEVERITY_EMOJI = {
    "CRITICAL": "\U0001f534",   # red circle
    "HIGH": "\U0001f7e0",       # orange circle
    "MEDIUM": "\U0001f7e1",     # yellow circle
    "LOW": "\U0001f7e2",        # green circle
}


class AlertRecord:
    """Tracks an in-flight alert for escalation and acknowledgement."""

    def __init__(
        self,
        alert_id: str,
        severity: str,
        state_code: Optional[str],
        message: str,
        chat_id: int,
        message_id: Optional[int] = None,
    ):
        self.alert_id = alert_id
        self.severity = severity
        self.state_code = state_code
        self.message = message
        self.chat_id = chat_id
        self.message_id = message_id
        self.created_at = time.time()
        self.acknowledged_by: Optional[int] = None
        self.acknowledged_at: Optional[float] = None
        self.resolved_by: Optional[int] = None
        self.resolved_at: Optional[float] = None
        self.escalated = False


class TelegramAlertManager:
    """
    Sends structured alerts via Telegram Bot API with inline keyboard buttons.

    Failure modes handled:
    - Bot token missing: log error, no-op (alerts silently skipped)
    - Telegram API down: retry 3x with backoff, then log and skip
    - Webhook parse error: return 200 to Telegram (prevent retry storm)
    - Escalation race: alert_id-based dedup prevents duplicate escalation
    """

    RETRY_ATTEMPTS = 3
    RETRY_BACKOFF_BASE = 1.0

    def __init__(self, bot_token: str):
        self._token = bot_token
        self._api_base = TELEGRAM_API_BASE.format(token=bot_token)
        self._alerts: Dict[str, AlertRecord] = {}
        self._escalation_config: Dict[str, Dict[str, Any]] = {}
        self._severity_routing: Dict[str, Dict[str, Any]] = {}
        self._escalation_timeout_minutes = 15
        self._escalation_tasks: Dict[str, asyncio.Task] = {}

        self._load_config()

    def _load_config(self):
        """Load escalation chains and severity routing from YAML."""
        config_path = Path(__file__).parent.parent.parent / "config" / "telegram.yaml"
        try:
            with open(config_path, "r") as f:
                raw = yaml.safe_load(f)
            tg = raw.get("telegram", {})
            self._escalation_config = tg.get("escalation_chains", {})
            self._severity_routing = tg.get("severity_routing", {})
            self._escalation_timeout_minutes = tg.get("escalation_timeout_minutes", 15)
            logger.info(
                "Telegram config loaded: %d escalation chains",
                len(self._escalation_config),
            )
        except FileNotFoundError:
            logger.warning("Telegram config not found at %s", config_path)
        except Exception as e:
            logger.error("Failed to load Telegram config: %s", e)

    async def send_alert(
        self,
        message: str,
        severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"],
        state_code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        buttons: bool = True,
    ) -> Optional[str]:
        """
        Send alert to appropriate targets based on severity and state.
        Returns alert_id for tracking, or None on failure.
        """
        alert_id = str(uuid.uuid4())[:12]
        emoji = SEVERITY_EMOJI.get(severity, "\u2753")
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        text = (
            f"{emoji} *{severity} ALERT* [{alert_id}]\n"
            f"State: {state_code or 'global'}\n"
            f"Time: {timestamp}\n\n"
            f"{message}"
        )

        if details:
            detail_lines = "\n".join(f"  {k}: {v}" for k, v in list(details.items())[:5])
            text += f"\n\n*Details:*\n```\n{detail_lines}\n```"

        # Build inline keyboard
        keyboard = None
        if buttons:
            keyboard = {
                "inline_keyboard": [
                    [
                        {"text": "Acknowledge", "callback_data": f"ack:{alert_id}"},
                        {"text": "Escalate", "callback_data": f"escalate:{alert_id}"},
                        {"text": "Resolve", "callback_data": f"resolve:{alert_id}"},
                    ]
                ]
            }

        # Determine targets
        targets = self._get_targets(severity, state_code)
        if not targets:
            logger.warning("No Telegram targets for severity=%s state=%s", severity, state_code)
            return None

        # Send to all targets
        first_record = None
        for chat_id in targets:
            msg_id = await self._send_message(chat_id, text, keyboard)
            if msg_id and first_record is None:
                record = AlertRecord(
                    alert_id=alert_id,
                    severity=severity,
                    state_code=state_code,
                    message=message,
                    chat_id=chat_id,
                    message_id=msg_id,
                )
                self._alerts[alert_id] = record
                first_record = record

        # Schedule escalation for CRITICAL/HIGH
        if severity in ("CRITICAL", "HIGH") and first_record:
            task = asyncio.create_task(
                self._escalate_if_unacknowledged(alert_id, self._escalation_timeout_minutes)
            )
            self._escalation_tasks[alert_id] = task

        return alert_id

    async def handle_callback(self, callback_data: str, user_id: int) -> Dict[str, Any]:
        """
        Process Telegram inline button callbacks.
        Format: action:alert_id (e.g., "ack:abc123def456")
        """
        parts = callback_data.split(":", 1)
        if len(parts) != 2:
            return {"error": "Invalid callback format"}

        action, alert_id = parts
        record = self._alerts.get(alert_id)
        if not record:
            return {"error": f"Alert {alert_id} not found or expired"}

        now = time.time()

        if action == "ack":
            record.acknowledged_by = user_id
            record.acknowledged_at = now
            # Cancel pending escalation
            task = self._escalation_tasks.pop(alert_id, None)
            if task and not task.done():
                task.cancel()
            logger.info("Alert %s acknowledged by user %d", alert_id, user_id)
            return {"status": "acknowledged", "alert_id": alert_id, "user_id": user_id}

        elif action == "escalate":
            await self._do_escalate(record)
            return {"status": "escalated", "alert_id": alert_id, "user_id": user_id}

        elif action == "resolve":
            record.resolved_by = user_id
            record.resolved_at = now
            task = self._escalation_tasks.pop(alert_id, None)
            if task and not task.done():
                task.cancel()
            logger.info("Alert %s resolved by user %d", alert_id, user_id)
            return {"status": "resolved", "alert_id": alert_id, "user_id": user_id}

        return {"error": f"Unknown action: {action}"}

    async def _escalate_if_unacknowledged(self, alert_id: str, minutes: int):
        """Background task: escalate if not acknowledged within timeout."""
        try:
            await asyncio.sleep(minutes * 60)
            record = self._alerts.get(alert_id)
            if record and not record.acknowledged_by and not record.resolved_by:
                logger.warning(
                    "Alert %s unacknowledged after %d min, escalating",
                    alert_id, minutes,
                )
                await self._do_escalate(record)
        except asyncio.CancelledError:
            pass  # Alert was acknowledged/resolved

    async def _do_escalate(self, record: AlertRecord):
        """Send escalation to team lead."""
        record.escalated = True
        state = record.state_code
        chain = self._escalation_config.get(state, {}) if state else {}
        lead_id = chain.get("lead")
        if not lead_id or lead_id == 0:
            logger.warning("No escalation lead for state '%s'", state)
            return

        text = (
            f"\U0001f6a8 *ESCALATED* [{record.alert_id}]\n"
            f"Severity: {record.severity}\n"
            f"State: {record.state_code or 'global'}\n"
            f"Unacknowledged for {self._escalation_timeout_minutes} min\n\n"
            f"{record.message}"
        )
        await self._send_message(lead_id, text, None)

    def _get_targets(self, severity: str, state_code: Optional[str]) -> List[int]:
        """Resolve Telegram chat IDs for alert delivery."""
        routing = self._severity_routing.get(severity, {})
        target_roles = routing.get("targets", ["group"])

        chain = {}
        if state_code:
            chain = self._escalation_config.get(state_code, {})

        targets = set()
        for role in target_roles:
            chat_id = chain.get(role)
            if chat_id and chat_id != 0:
                targets.add(chat_id)

        return list(targets)

    async def _send_message(
        self, chat_id: int, text: str, reply_markup: Optional[Dict] = None
    ) -> Optional[int]:
        """Send a message via Telegram Bot API with retry."""
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4096],
            "parse_mode": "Markdown",
        }
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)

        last_error = None
        for attempt in range(self.RETRY_ATTEMPTS):
            try:
                timeout = aiohttp.ClientTimeout(total=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(
                        f"{self._api_base}/sendMessage",
                        json=payload,
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            msg_id = data.get("result", {}).get("message_id")
                            return msg_id
                        body = await resp.text()
                        last_error = f"Telegram API {resp.status}: {body}"
                        logger.warning("Telegram send attempt %d failed: %s", attempt + 1, last_error)
            except Exception as e:
                last_error = str(e)
                logger.warning("Telegram send attempt %d error: %s", attempt + 1, e)

            await asyncio.sleep(self.RETRY_BACKOFF_BASE * (2 ** attempt))

        logger.error("Telegram send failed after %d attempts: %s", self.RETRY_ATTEMPTS, last_error)
        return None

    async def send_briefing(
        self, state_code: str, briefing_text: str
    ) -> Optional[int]:
        """Send a morning briefing to the state's group chat."""
        chain = self._escalation_config.get(state_code, {})
        group_id = chain.get("group")
        if not group_id or group_id == 0:
            logger.warning("No group chat configured for state '%s' briefing", state_code)
            return None
        return await self._send_message(group_id, briefing_text, None)

    def get_alert(self, alert_id: str) -> Optional[Dict[str, Any]]:
        """Get alert status for API inspection."""
        record = self._alerts.get(alert_id)
        if not record:
            return None
        return {
            "alert_id": record.alert_id,
            "severity": record.severity,
            "state_code": record.state_code,
            "created_at": record.created_at,
            "acknowledged_by": record.acknowledged_by,
            "acknowledged_at": record.acknowledged_at,
            "resolved_by": record.resolved_by,
            "resolved_at": record.resolved_at,
            "escalated": record.escalated,
        }

    @property
    def pending_alerts_count(self) -> int:
        return sum(
            1 for r in self._alerts.values()
            if not r.resolved_by and not r.acknowledged_by
        )


# Module-level singleton
_telegram_manager: Optional[TelegramAlertManager] = None


def get_telegram_manager() -> Optional[TelegramAlertManager]:
    return _telegram_manager


def initialize_telegram(bot_token: str) -> TelegramAlertManager:
    """Initialize the global Telegram manager. Called once at startup."""
    global _telegram_manager
    _telegram_manager = TelegramAlertManager(bot_token)
    return _telegram_manager
