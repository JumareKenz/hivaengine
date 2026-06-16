"""
WhatsApp session-based chatbot router.

Resolves which chatbot slug should handle a message from a given WhatsApp
number. State is stored in Redis with a configurable TTL so conversations
survive disconnects but expire after inactivity.

Routing flow per incoming message
──────────────────────────────────
1. Reset command ("menu", "0", "hi", etc.)  →  clear state, show menu
2. Pending menu selection + numeric reply   →  store selection, confirm
3. Routing state exists in Redis            →  use it (refresh TTL)
4. Clinical keyword fast-path              →  auto-route to clinical bot
5. Single active chatbot                   →  auto-route, skip menu
6. Multiple chatbots, no state             →  show selection menu

Redis keys
──────────
  hiva:wa:routing:{wa_id}  → chatbot slug (TTL = WHATSAPP_SESSION_TTL_SECONDS)
  hiva:wa:pending:{wa_id}  → "1" while menu has been shown and selection pending
"""

import logging
from typing import List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chatbot import Chatbot, ChatbotStatus

ADMIN_SLUG = "__admin__"   # sentinel — triggers admin NL-to-SQL flow, not a real chatbot

logger = logging.getLogger(__name__)

_ROUTING_PREFIX = "hiva:wa:routing:"
_PENDING_PREFIX = "hiva:wa:pending:"

# Commands that reset the chatbot selection and show the menu.
# Only explicit navigation words — NOT conversational greetings like "hi"/"hello"
# which users type naturally after they are already connected to a bot.
_RESET_COMMANDS = frozenset(
    {"menu", "0", "restart", "back"}
)

# If any of these words appear in the message and no routing state exists,
# auto-route to WHATSAPP_CLINICAL_CHATBOT_SLUG without showing the menu.
_CLINICAL_KEYWORDS = frozenset(
    {
        "bleed", "bleeding", "blood", "haemorrhage", "hemorrhage", "pph",
        "postpartum", "delivery", "birth", "labour", "labor", "contraction",
        "maternal", "midwife", "midwifery", "clinical", "nurse", "doctor",
        "hospital", "emergency", "urgent", "pain", "cramp", "fever",
        "antenatal", "postnatal", "pregnancy", "pregnant", "newborn",
        "infant", "baby", "breastfeed",
    }
)


# ── Redis helpers ─────────────────────────────────────────────────────────────

def _routing_key(wa_id: str) -> str:
    return f"{_ROUTING_PREFIX}{wa_id}"


def _pending_key(wa_id: str) -> str:
    return f"{_PENDING_PREFIX}{wa_id}"


async def _redis_get(redis, key: str) -> Optional[str]:
    try:
        val = await redis.get(key)
        if val is None:
            return None
        return val.decode() if isinstance(val, bytes) else str(val)
    except Exception as exc:
        logger.debug("Redis GET %s failed: %s", key, exc)
        return None


async def _redis_setex(redis, key: str, ttl: int, value: str) -> None:
    try:
        await redis.setex(key, ttl, value)
    except Exception as exc:
        logger.warning("Redis SETEX %s failed: %s", key, exc)


async def _redis_delete(redis, *keys: str) -> None:
    try:
        await redis.delete(*keys)
    except Exception as exc:
        logger.debug("Redis DELETE failed: %s", exc)


# ── Public helpers ────────────────────────────────────────────────────────────

def is_reset_command(text: str) -> bool:
    return text.strip().lower() in _RESET_COMMANDS


def has_clinical_keywords(text: str) -> bool:
    words = set(text.lower().split())
    return bool(words & _CLINICAL_KEYWORDS)


# ── DB helpers ────────────────────────────────────────────────────────────────

async def _fetch_active_chatbots(db: AsyncSession) -> List[Chatbot]:
    result = await db.execute(
        select(Chatbot)
        .where(Chatbot.status == ChatbotStatus.ACTIVE)
        .order_by(Chatbot.name)
    )
    return list(result.scalars().all())


def _build_menu(chatbots: List[Chatbot]) -> str:
    lines = [
        "*Welcome to HIVA!*",
        "_Hayok Intelligent Virtual Assistant_\n",
        "An AI platform built for Africa's healthcare infrastructure — connecting data, deploying intelligent assistants, and serving front-line health workers and state agencies.",
        "We provide Intelligent Policy Assistants, multilingual support, and real-time intelligence to state health agencies and organisations, bridging the gap between policy and patient care.\n",
        "Select an assistant to get started:\n",
    ]
    for i, bot in enumerate(chatbots, start=1):
        lines.append(f"  {i}. {bot.name}")
    # Admin option always appears last
    admin_num = len(chatbots) + 1
    lines.append(f"  {admin_num}. 🔐 Admin Access")
    lines.append("\nReply with a *number* to get started, or type *menu* at any time to return here.")
    return "\n".join(lines)


# ── Main resolver ─────────────────────────────────────────────────────────────

async def resolve_chatbot(
    wa_id: str,
    text: str,
    db: AsyncSession,
    redis,
    ttl: int,
    clinical_slug: str = "",
) -> Tuple[Optional[str], Optional[str]]:
    """
    Decide which chatbot handles this message.

    Returns (slug, reply_override):
      slug           — chatbot slug to pass to query_chatbot(); None if no RAG call needed.
      reply_override — pre-built text to send to the user instead of calling RAG; None if RAG should run.

    Exactly one of the two will be non-None (or both None to silently drop).
    """
    clean = text.strip()

    # ── 1. Reset command ──────────────────────────────────────────────────────
    if is_reset_command(clean):
        if redis:
            await _redis_delete(redis, _routing_key(wa_id), _pending_key(wa_id))
        chatbots = await _fetch_active_chatbots(db)
        if not chatbots:
            return None, "No assistants are currently available. Please try again later."
        if len(chatbots) == 1:
            await _redis_setex(redis, _routing_key(wa_id), ttl, chatbots[0].slug)
            return chatbots[0].slug, None
        if redis:
            await _redis_setex(redis, _pending_key(wa_id), ttl, "1")
        return None, _build_menu(chatbots)

    # ── 2. Pending menu selection ─────────────────────────────────────────────
    pending = await _redis_get(redis, _pending_key(wa_id)) if redis else None
    if pending:
        chatbots = await _fetch_active_chatbots(db)
        try:
            choice = int(clean)
            admin_num = len(chatbots) + 1
            if choice == admin_num:
                # Admin option selected — clear pending, route to admin flow
                if redis:
                    await _redis_delete(redis, _pending_key(wa_id))
                    await _redis_setex(redis, _routing_key(wa_id), ttl, ADMIN_SLUG)
                return ADMIN_SLUG, None
            if 1 <= choice <= len(chatbots):
                selected = chatbots[choice - 1]
                if redis:
                    await _redis_setex(redis, _routing_key(wa_id), ttl, selected.slug)
                    await _redis_delete(redis, _pending_key(wa_id))
                return (
                    selected.slug,
                    f"You're now connected to *{selected.name}*.\nGo ahead — ask your question.",
                )
        except (ValueError, TypeError):
            pass
        # Invalid selection — show menu again
        return None, _build_menu(chatbots)

    # ── 3. Existing routing ───────────────────────────────────────────────────
    stored_slug = await _redis_get(redis, _routing_key(wa_id)) if redis else None
    if stored_slug:
        # Refresh TTL on every message so active conversations don't expire mid-session
        if redis:
            await _redis_setex(redis, _routing_key(wa_id), ttl, stored_slug)
        return stored_slug, None

    # ── 4. Clinical keyword fast-path ─────────────────────────────────────────
    if clinical_slug and has_clinical_keywords(clean):
        if redis:
            await _redis_setex(redis, _routing_key(wa_id), ttl, clinical_slug)
        return clinical_slug, None

    # ── 5 / 6. No state — check chatbot count ────────────────────────────────
    chatbots = await _fetch_active_chatbots(db)
    if not chatbots:
        return None, "No assistants are currently available. Please try again later."

    if len(chatbots) == 1:
        # Only one option — skip the menu and route directly
        if redis:
            await _redis_setex(redis, _routing_key(wa_id), ttl, chatbots[0].slug)
        return chatbots[0].slug, None

    # Multiple chatbots — show selection menu
    if redis:
        await _redis_setex(redis, _pending_key(wa_id), ttl, "1")
    return None, _build_menu(chatbots)
