"""
Feature flags for HIVA services.

Each flag is read from an environment variable at import time.
Default: False, except VOICE_TEST_UI_ENABLED (True).

Usage:
    from shared.feature_flags import flags, require_flag

    # Check a flag
    if flags.voice_enabled:
        ...

    # Guard a FastAPI route — raises HTTP 404 if flag is off
    @router.get("/voice/stream")
    async def stream(_: None = Depends(require_flag("voice_enabled"))):
        ...
"""

import os
from dataclasses import dataclass

from fastapi import HTTPException


def _bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name, "").strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


@dataclass(frozen=True)
class _Flags:
    # Voice push-to-talk service (Port 8500)
    voice_enabled: bool

    # AI triage / routing agent
    triage_agent_enabled: bool

    # Multi-language query support
    multilingual_enabled: bool

    # Reporting dashboard and export endpoints
    reporting_enabled: bool

    # WhatsApp channel integration
    whatsapp_enabled: bool

    # Voice test UI served at /voice/test (dev/staging only)
    voice_test_ui_enabled: bool


flags = _Flags(
    voice_enabled=_bool("VOICE_ENABLED", False),
    triage_agent_enabled=_bool("TRIAGE_AGENT_ENABLED", False),
    multilingual_enabled=_bool("MULTILINGUAL_ENABLED", False),
    reporting_enabled=_bool("REPORTING_ENABLED", False),
    whatsapp_enabled=_bool("WHATSAPP_ENABLED", False),
    voice_test_ui_enabled=_bool("VOICE_TEST_UI_ENABLED", True),
)


def require_flag(flag_name: str):
    """
    FastAPI dependency factory. Returns a no-op dependency when the flag is on;
    raises HTTP 404 (feature not found) when it is off.

    Args:
        flag_name: Attribute name on the ``flags`` singleton, e.g. "voice_enabled".

    Raises:
        AttributeError: If ``flag_name`` does not exist on ``_Flags``.
        HTTPException: 404 when the flag is False.
    """
    if not hasattr(flags, flag_name):
        raise AttributeError(f"Unknown feature flag: '{flag_name}'")

    async def _guard() -> None:
        if not getattr(flags, flag_name):
            raise HTTPException(status_code=404, detail="Not found")

    return _guard
