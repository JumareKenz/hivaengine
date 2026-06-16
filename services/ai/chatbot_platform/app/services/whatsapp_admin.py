"""
WhatsApp Admin Chat — NL-to-SQL bridge to Port 8001.

Authentication uses a shared admin password stored in the WHATSAPP_ADMIN_PASSWORD
environment variable.  The user selects a state, then types the password once.
Up to 3 wrong attempts locks the flow; the user must type *menu* to restart.

State machine (Redis-backed):
  select_state  →  enter_password  →  active

Redis keys (all scoped to wa_id):
  hiva:wa:admin:step:{wa_id}             →  "select_state" | "enter_password" | "active"
  hiva:wa:admin:state:{wa_id}            →  selected state name, e.g. "Osun"
  hiva:wa:admin:pw_attempts:{wa_id}      →  failed password attempt counter (max 3)
  hiva:wa:admin:session:{wa_id}          →  Port 8001 session_id for conversation continuity

Public API
──────────
  start_admin_flow(wa_id, redis) -> str                                    — call when user picks Admin from menu
  handle_admin_message(wa_id, text, redis, msg_id, phone_id, token) -> str — call for every subsequent message
  clear_admin_state(wa_id, redis) -> None                                  — call when user types menu/back/0
"""

import logging
import uuid
from typing import Optional

import httpx

from app.core.config import settings
from app.services.whatsapp_client import react

# Short social messages that should never reach the NL-to-SQL engine
_SOCIAL_REPLIES: dict[frozenset, str] = {
    frozenset({"thank you", "thanks", "thank u", "thx", "tq", "tysm"}):
        "You're welcome! Feel free to ask another question.",
    frozenset({"ok", "okay", "alright", "got it", "noted", "sure", "great", "nice", "cool"}):
        "Understood. What else would you like to know?",
    frozenset({"hello", "hi", "hey", "good morning", "good afternoon", "good evening", "howdy"}):
        "Hi! Go ahead — ask your question and I'll query the database for you.",
    frozenset({"bye", "goodbye", "see you", "later", "ciao", "done", "exit", "quit", "logout"}):
        "Session still active. Type *menu* when you are done to exit admin mode.",
}

logger = logging.getLogger(__name__)

_PREFIX = "hiva:wa:admin:"

_STEP_KEY      = lambda wa_id: f"{_PREFIX}step:{wa_id}"
_STATE_KEY     = lambda wa_id: f"{_PREFIX}state:{wa_id}"
_ATTEMPTS_KEY  = lambda wa_id: f"{_PREFIX}pw_attempts:{wa_id}"
_SESSION_KEY   = lambda wa_id: f"{_PREFIX}session:{wa_id}"

_MAX_PW_ATTEMPTS = 3


# ── Redis helpers ─────────────────────────────────────────────────────────────

async def _rget(redis, key: str) -> Optional[str]:
    try:
        val = await redis.get(key)
        return val.decode() if isinstance(val, bytes) else (val or None)
    except Exception as exc:
        logger.debug("Redis GET %s: %s", key, exc)
        return None


async def _rset(redis, key: str, ttl: int, value: str) -> None:
    try:
        await redis.setex(key, ttl, value)
    except Exception as exc:
        logger.warning("Redis SETEX %s: %s", key, exc)


async def _rinc(redis, key: str, ttl: int) -> int:
    """Increment a counter, setting TTL on first write. Returns new value."""
    try:
        val = await redis.incr(key)
        if val == 1:
            await redis.expire(key, ttl)
        return val
    except Exception as exc:
        logger.debug("Redis INCR %s: %s", key, exc)
        return 0


async def _rdel(redis, *keys: str) -> None:
    try:
        await redis.delete(*keys)
    except Exception as exc:
        logger.debug("Redis DEL: %s", exc)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _state_list() -> list[str]:
    return [s.strip() for s in settings.WHATSAPP_ADMIN_STATES.split(",") if s.strip()]


def _build_state_menu() -> str:
    lines = ["*Admin Access — State Selection*\n", "Which state's data would you like to query?\n"]
    for i, state in enumerate(_state_list(), start=1):
        lines.append(f"  {i}. {state}")
    lines.append("\nReply with a number to continue.")
    return "\n".join(lines)


def _auth_ttl() -> int:
    return settings.WHATSAPP_ADMIN_AUTH_TTL_SECONDS


def _session_ttl() -> int:
    return settings.WHATSAPP_ADMIN_SESSION_TTL_SECONDS


def _check_password(entered: str) -> bool:
    """Return True if entered password matches the configured admin password."""
    admin_pw = settings.WHATSAPP_ADMIN_PASSWORD
    if not admin_pw:
        logger.error("WHATSAPP_ADMIN_PASSWORD is not set — admin access disabled")
        return False
    return entered.strip() == admin_pw


# ── Public entry points ───────────────────────────────────────────────────────

async def start_admin_flow(wa_id: str, redis) -> str:
    """Called when user selects Admin from the main menu."""
    await clear_admin_state(wa_id, redis)
    await _rset(redis, _STEP_KEY(wa_id), _auth_ttl(), "select_state")
    return _build_state_menu()


async def handle_admin_message(
    wa_id: str,
    text: str,
    redis,
    msg_id: str = "",
    phone_id: str = "",
    token: str = "",
) -> str:
    """Drive the admin state machine for every message in the admin flow."""
    step = await _rget(redis, _STEP_KEY(wa_id))

    if step == "select_state":
        return await _handle_state_selection(wa_id, text, redis)

    if step == "enter_password":
        return await _handle_password(wa_id, text, redis)

    if step == "active":
        return await _handle_query(wa_id, text, redis, msg_id, phone_id, token)

    # Stale / expired step — restart
    return await start_admin_flow(wa_id, redis)


async def clear_admin_state(wa_id: str, redis) -> None:
    await _rdel(
        redis,
        _STEP_KEY(wa_id), _STATE_KEY(wa_id),
        _ATTEMPTS_KEY(wa_id), _SESSION_KEY(wa_id),
    )


# ── Step handlers ─────────────────────────────────────────────────────────────

async def _handle_state_selection(wa_id: str, text: str, redis) -> str:
    states = _state_list()
    try:
        choice = int(text.strip())
        if 1 <= choice <= len(states):
            selected = states[choice - 1]
            await _rset(redis, _STATE_KEY(wa_id), _auth_ttl(), selected)
            await _rdel(redis, _ATTEMPTS_KEY(wa_id))
            await _rset(redis, _STEP_KEY(wa_id), _auth_ttl(), "enter_password")

            return (
                f"*{selected} State* selected.\n\n"
                "🔐 Please enter the admin password to continue."
            )
    except (ValueError, TypeError):
        pass
    return _build_state_menu()


async def _handle_password(wa_id: str, text: str, redis) -> str:
    if not settings.WHATSAPP_ADMIN_PASSWORD:
        await clear_admin_state(wa_id, redis)
        return (
            "Admin access is not configured on this server.\n"
            "Please contact your system administrator."
        )

    if _check_password(text):
        # Correct — open the session
        state = await _rget(redis, _STATE_KEY(wa_id)) or ""
        session_id = f"wa-admin:{wa_id}:{uuid.uuid4().hex[:8]}"

        await _rdel(redis, _ATTEMPTS_KEY(wa_id))
        await _rset(redis, _STEP_KEY(wa_id),    _session_ttl(), "active")
        await _rset(redis, _STATE_KEY(wa_id),   _session_ttl(), state)
        await _rset(redis, _SESSION_KEY(wa_id), _session_ttl(), session_id)

        return (
            f"✅ *Access granted — {state} State*\n\n"
            "You can now query the database in plain language. For example:\n"
            "  • _How many claims were submitted this month?_\n"
            "  • _Show top 5 facilities by enrollment_\n"
            "  • _What is the total premium collected?_\n\n"
            "Type *menu* at any time to exit admin mode."
        )

    # Wrong password
    attempts = await _rinc(redis, _ATTEMPTS_KEY(wa_id), _auth_ttl())
    remaining = _MAX_PW_ATTEMPTS - attempts
    if remaining <= 0:
        await clear_admin_state(wa_id, redis)
        return (
            "Too many incorrect attempts. Access has been locked.\n"
            "Type *menu* and select Admin again to restart."
        )
    return (
        f"Incorrect password. {remaining} attempt{'s' if remaining != 1 else ''} remaining."
    )


async def _handle_query(
    wa_id: str,
    text: str,
    redis,
    msg_id: str = "",
    phone_id: str = "",
    token: str = "",
) -> str:
    state   = await _rget(redis, _STATE_KEY(wa_id)) or ""
    session = await _rget(redis, _SESSION_KEY(wa_id)) or f"wa-admin:{wa_id}"

    # Refresh TTL on every message
    await _rset(redis, _STEP_KEY(wa_id),    _session_ttl(), "active")
    await _rset(redis, _STATE_KEY(wa_id),   _session_ttl(), state)
    await _rset(redis, _SESSION_KEY(wa_id), _session_ttl(), session)

    # Handle social / conversational phrases without hitting Port 8001
    lower = text.strip().lower()
    for phrases, reply in _SOCIAL_REPLIES.items():
        if lower in phrases:
            return reply

    # Show ⏳ reaction while Port 8001 processes
    if msg_id and phone_id and token:
        await react(phone_id, wa_id, msg_id, "⏳", token)

    contextual_query = f"[{state} State] {text}" if state else text
    result = await _query_port_8001(contextual_query, session)

    # Remove ⏳ reaction
    if msg_id and phone_id and token:
        await react(phone_id, wa_id, msg_id, "", token)

    return result


# ── Port 8001 caller ──────────────────────────────────────────────────────────

async def _query_port_8001(query: str, session_id: str) -> str:
    url     = f"{settings.ADMIN_CHAT_INTERNAL_URL}/api/v1/admin/query"
    api_key = settings.ADMIN_CHAT_API_KEY

    if not api_key:
        logger.error("ADMIN_CHAT_API_KEY not set — cannot call Port 8001")
        return "Admin query service is not configured. Please contact your system administrator."

    payload = {"query": query, "session_id": session_id, "refine_query": True}
    headers = {"X-API-Key": api_key, "Content-Type": "application/json"}

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, json=payload, headers=headers)

        if resp.status_code != 200:
            logger.error("Port 8001 query failed [%s]: %s", resp.status_code, resp.text[:300])
            return "The admin query service returned an error. Please try again in a moment."

        result = resp.json()
        if not result.get("success"):
            err = result.get("error", "Unknown error")
            logger.warning("Port 8001 query unsuccessful: %s", err)
            return f"Could not process that query: {err}"

        return _format_response(result)

    except httpx.TimeoutException:
        logger.warning("Port 8001 query timed out for session %s", session_id)
        return "The query took too long to process. Try a more specific question."
    except Exception as exc:
        logger.error("Port 8001 query exception: %s", exc)
        return "Something went wrong while processing your query. Please try again."


def _format_response(result: dict) -> str:
    summary = (result.get("summary") or "").strip()
    data    = result.get("data") or []
    rows    = result.get("row_count") or len(data)

    parts = []

    if summary:
        parts.append(summary)

    if data and len(data) <= 10:
        header = list(data[0].keys())
        lines  = ["```"]
        lines.append("  ".join(str(h)[:14] for h in header))
        lines.append("─" * min(60, len("  ".join(str(h)[:14] for h in header))))
        for row in data:
            lines.append("  ".join(str(row.get(h, ""))[:14] for h in header))
        lines.append("```")
        parts.append("\n".join(lines))
    elif rows > 10:
        parts.append(f"_(showing summary of {rows} records)_")

    if not parts:
        return "Query completed but no results were returned."

    return "\n\n".join(parts)
