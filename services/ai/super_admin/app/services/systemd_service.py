"""systemd service control (status, restart) for HIVA services."""

import logging
import subprocess
from typing import Optional

logger = logging.getLogger(__name__)

KNOWN_SERVICES = {
    "hiva-main-rag": {
        "display_name": "Main RAG Service",
        "port": 8000,
        "health_path": "/health",
    },
    "hiva-admin-chat": {
        "display_name": "Admin Chat (NL-to-SQL)",
        "port": 8001,
        "health_path": "/health",
    },
    "hiva-chatbot-platform": {
        "display_name": "Chatbot Platform",
        "port": 8400,
        "health_path": "/api/v1/health",
    },
    "hiva-voice": {
        "display_name": "Voice Service",
        "port": 8500,
        "health_path": "/voice/health",
    },
    "hiva-celery-worker": {
        "display_name": "Celery Document Worker",
        "port": None,
        "health_path": None,
    },
}


def get_systemd_status(unit_name: str) -> dict:
    """Return parsed systemd status for a unit."""
    try:
        result = subprocess.run(
            ["systemctl", "show", unit_name,
             "--property=ActiveState,SubState,MainPID,MemoryCurrent,CPUUsageNSec"],
            capture_output=True, text=True, timeout=5,
        )
        props = {}
        for line in result.stdout.strip().splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                props[k] = v

        memory_bytes = int(props.get("MemoryCurrent", 0) or 0)
        memory_mb = memory_bytes / 1024 / 1024 if memory_bytes > 0 else None

        uptime_ns = int(props.get("CPUUsageNSec", 0) or 0)
        uptime_s = uptime_ns // 1_000_000_000 if uptime_ns > 0 else None

        return {
            "active_state": props.get("ActiveState", "unknown"),
            "sub_state": props.get("SubState", "unknown"),
            "pid": props.get("MainPID", "0"),
            "memory_mb": round(memory_mb, 1) if memory_mb else None,
            "uptime_seconds": uptime_s,
        }
    except Exception as e:
        logger.error("systemctl show %s failed: %s", unit_name, e)
        return {"active_state": "unknown", "sub_state": "unknown", "pid": "0",
                "memory_mb": None, "uptime_seconds": None}


def restart_service(unit_name: str) -> tuple[bool, str]:
    """Restart a systemd unit. Returns (success, message)."""
    if unit_name not in KNOWN_SERVICES:
        return False, f"Unknown service: {unit_name}"
    try:
        result = subprocess.run(
            ["systemctl", "restart", unit_name],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            return True, f"Service {unit_name} restarted successfully"
        return False, result.stderr.strip() or "Restart failed (non-zero exit)"
    except subprocess.TimeoutExpired:
        return False, "Restart command timed out"
    except Exception as e:
        return False, str(e)
