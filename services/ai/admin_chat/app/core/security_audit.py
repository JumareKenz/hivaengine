"""
Security Audit Logger - Immutable, tamper-evident security event logging.
Hash-chained entries for tamper detection. PHI-safe.
"""
import hashlib
import json
import time
import uuid
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List, Literal
from dataclasses import dataclass, field, asdict

logger = logging.getLogger("hiva.security")


@dataclass
class RequestContext:
    """Context from the incoming HTTP request"""
    client_ip: str = "unknown"
    user_agent: str = "unknown"
    query_id: str = ""
    path: str = ""
    method: str = ""


@dataclass
class SecurityAuditEntry:
    """Single immutable audit entry"""
    entry_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = ""
    event_type: str = ""
    severity: str = "LOW"
    user_id: Optional[str] = None
    state_code: Optional[str] = None
    ip_address: str = "unknown"
    user_agent: str = "unknown"
    query_id: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    previous_hash: str = ""
    entry_hash: str = ""

    def compute_hash(self, previous_hash: str) -> str:
        """Compute SHA-256 hash for tamper evidence"""
        self.previous_hash = previous_hash
        payload = json.dumps({
            "entry_id": self.entry_id,
            "timestamp": self.timestamp,
            "event_type": self.event_type,
            "severity": self.severity,
            "user_id": self.user_id,
            "state_code": self.state_code,
            "details": self.details,
            "previous_hash": self.previous_hash,
        }, sort_keys=True)
        self.entry_hash = hashlib.sha256(payload.encode()).hexdigest()
        return self.entry_hash


# PHI patterns to redact from audit details
PHI_PATTERNS = [
    "patient", "enrollee", "beneficiary", "nhis_id", "phone",
    "address", "dob", "date_of_birth", "email", "nin",
    "name", "first_name", "last_name", "full_name",
]


class SecurityAuditLogger:
    """
    Immutable security event logging with hash chaining.
    Append-only in-memory store (extensible to PostgreSQL/file).
    """

    CRITICAL_EVENTS = [
        "ISOLATION_VIOLATION_ATTEMPT",
        "UNAUTHORIZED_STATE_ACCESS",
        "SQL_INJECTION_BLOCKED",
        "CROSS_STATE_QUERY_BLOCKED",
        "PRIVILEGE_ESCALATION_ATTEMPT",
        "RATE_LIMIT_EXCEEDED",
        "FAILED_AUTHENTICATION_BURST",
        "INVALID_JWT_TOKEN",
    ]

    def __init__(self):
        self._entries: List[SecurityAuditEntry] = []
        self._last_hash: str = "GENESIS"
        self._failed_auth_tracker: Dict[str, List[float]] = {}  # ip -> timestamps

    def log_security_event(
        self,
        event_type: str,
        severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        user_id: Optional[str] = None,
        state_code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        request_context: Optional[RequestContext] = None,
    ) -> SecurityAuditEntry:
        """Log a security event with tamper-evident hash chaining."""
        ctx = request_context or RequestContext()
        sanitized = self._sanitize_details(details or {})

        entry = SecurityAuditEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            event_type=event_type,
            severity=severity,
            user_id=user_id,
            state_code=state_code,
            ip_address=ctx.client_ip,
            user_agent=ctx.user_agent,
            query_id=ctx.query_id,
            details=sanitized,
        )
        entry.compute_hash(self._last_hash)
        self._last_hash = entry.entry_hash
        self._entries.append(entry)

        # Log to structured logger
        log_data = {
            "event": event_type,
            "severity": severity,
            "user": user_id,
            "state": state_code,
            "ip": ctx.client_ip,
            "query_id": ctx.query_id,
        }

        if severity == "CRITICAL":
            logger.critical(f"[SECURITY] {json.dumps(log_data)}")
        elif severity == "HIGH":
            logger.error(f"[SECURITY] {json.dumps(log_data)}")
        elif severity == "MEDIUM":
            logger.warning(f"[SECURITY] {json.dumps(log_data)}")
        else:
            logger.info(f"[SECURITY] {json.dumps(log_data)}")

        # Send Telegram alert for CRITICAL and HIGH events
        if severity in ("CRITICAL", "HIGH"):
            self._fire_telegram_alert(event_type, severity, state_code, sanitized)

        return entry

    def track_failed_auth(self, ip: str) -> bool:
        """
        Track failed auth attempts. Returns True if burst detected (>5 in 60s).
        """
        now = time.time()
        if ip not in self._failed_auth_tracker:
            self._failed_auth_tracker[ip] = []

        # Clean old entries
        self._failed_auth_tracker[ip] = [
            t for t in self._failed_auth_tracker[ip] if now - t < 60
        ]
        self._failed_auth_tracker[ip].append(now)

        if len(self._failed_auth_tracker[ip]) > 5:
            self.log_security_event(
                event_type="FAILED_AUTHENTICATION_BURST",
                severity="HIGH",
                details={"ip": ip, "count": len(self._failed_auth_tracker[ip])},
                request_context=RequestContext(client_ip=ip),
            )
            return True
        return False

    def verify_chain_integrity(self) -> tuple:
        """
        Verify hash chain integrity. Returns (is_valid, broken_at_index).
        """
        if not self._entries:
            return True, -1

        prev_hash = "GENESIS"
        for i, entry in enumerate(self._entries):
            expected = SecurityAuditEntry(
                entry_id=entry.entry_id,
                timestamp=entry.timestamp,
                event_type=entry.event_type,
                severity=entry.severity,
                user_id=entry.user_id,
                state_code=entry.state_code,
                details=entry.details,
            )
            expected.compute_hash(prev_hash)
            if expected.entry_hash != entry.entry_hash:
                return False, i
            prev_hash = entry.entry_hash

        return True, -1

    def has_entry(self, **kwargs) -> bool:
        """Check if an entry matching criteria exists."""
        for entry in self._entries:
            match = True
            for key, val in kwargs.items():
                entry_val = getattr(entry, key, None)
                if entry_val is None and key == "attempted_state":
                    entry_val = entry.details.get("attempted_state")
                if entry_val != val:
                    match = False
                    break
            if match:
                return True
        return False

    def get_entries(
        self,
        event_type: Optional[str] = None,
        severity: Optional[str] = None,
        state_code: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Query audit entries with filters."""
        results = []
        for entry in reversed(self._entries):
            if event_type and entry.event_type != event_type:
                continue
            if severity and entry.severity != severity:
                continue
            if state_code and entry.state_code != state_code:
                continue
            results.append(asdict(entry))
            if len(results) >= limit:
                break
        return results

    def _sanitize_details(self, details: Dict[str, Any]) -> Dict[str, Any]:
        """Remove potential PHI from audit log details."""
        sanitized = {}
        for key, value in details.items():
            key_lower = key.lower()
            if any(phi in key_lower for phi in PHI_PATTERNS):
                sanitized[key] = "[REDACTED]"
            elif isinstance(value, str) and len(value) > 500:
                sanitized[key] = value[:200] + "...[TRUNCATED]"
            else:
                sanitized[key] = value
        return sanitized

    def _fire_telegram_alert(
        self,
        event_type: str,
        severity: str,
        state_code: Optional[str],
        details: Dict[str, Any],
    ):
        """Send Telegram alert for critical security events (fire-and-forget)."""
        try:
            import asyncio
            from app.core.telegram_alerts import get_telegram_manager
            manager = get_telegram_manager()
            if manager is None:
                return
            message = f"Security event: {event_type}"
            coro = manager.send_alert(
                message=message,
                severity=severity,
                state_code=state_code,
                details=details,
            )
            # Schedule as background task if running in event loop
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(coro)
            except RuntimeError:
                pass  # No event loop; skip async alert
        except Exception as e:
            logger.debug("Telegram alert dispatch failed: %s", e)

    @property
    def entry_count(self) -> int:
        return len(self._entries)


# Global singleton
security_audit = SecurityAuditLogger()
