"""Short-lived multi-turn context for the public ask gateway.

Each session holds a capped history list and a client-binding fingerprint so that
a stolen session_id from another network can't be replayed. Sessions live in the
same Redis DB as the rate limiter (PUBLIC_ASK_REDIS_DB).
"""

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass, field
from typing import List, Optional

from app.core.config import settings
from app.services.public_rate_limiter import get_public_redis, hash_ip

logger = logging.getLogger(__name__)


def _history_key(session_id: str) -> str:
    return f"hiva:pub:sess:{session_id}"


def _binding_key(session_id: str) -> str:
    return f"hiva:pub:sess:{session_id}:bind"


@dataclass
class SessionTurn:
    role: str           # "user" | "assistant"
    content: str
    mode: Optional[str] = None
    tenant_code: Optional[str] = None


@dataclass
class Session:
    session_id: str
    created: bool
    history: List[SessionTurn] = field(default_factory=list)


def _client_binding(ip: str, user_agent: str) -> str:
    return hashlib.sha256(
        f"{ip}|{user_agent[:200]}".encode("utf-8"),
    ).hexdigest()[:32]


async def load_or_create(
    session_id: Optional[str],
    ip: str,
    user_agent: str,
) -> Session:
    """Load a session or mint a fresh one.

    If session_id is supplied but the stored binding does not match the
    current (ip, user_agent) fingerprint, a new session is minted — this
    prevents cross-client replay of a leaked token without surfacing a
    confusing 401 to a casual user.
    """
    r = get_public_redis()
    binding = _client_binding(ip, user_agent)
    ttl = settings.PUBLIC_ASK_SESSION_TTL_SECONDS

    if session_id and r is not None:
        try:
            stored_binding = await r.get(_binding_key(session_id))
            if stored_binding and stored_binding == binding:
                raw = await r.lrange(_history_key(session_id), 0, -1)
                history = [
                    SessionTurn(**json.loads(item)) for item in raw
                ]
                # Refresh TTL on access so active sessions don't expire mid-chat
                await r.expire(_history_key(session_id), ttl)
                await r.expire(_binding_key(session_id), ttl)
                return Session(
                    session_id=session_id, created=False, history=history,
                )
            # binding mismatch OR missing — fall through to mint fresh session
            logger.info(
                "public_ask_session rebind ip_hash=%s old_session=%s",
                hash_ip(ip), session_id[:8],
            )
        except Exception as exc:
            logger.warning("public_ask_session load_error=%s", exc)

    new_sid = secrets.token_urlsafe(24)
    if r is not None:
        try:
            await r.set(_binding_key(new_sid), binding, ex=ttl)
        except Exception as exc:
            logger.warning("public_ask_session bind_error=%s", exc)
    return Session(session_id=new_sid, created=True, history=[])


async def append_turns(
    session_id: str, turns: List[SessionTurn],
) -> None:
    r = get_public_redis()
    if r is None:
        return
    key = _history_key(session_id)
    max_turns = settings.PUBLIC_ASK_MAX_TURNS
    try:
        pipe = r.pipeline(transaction=False)
        for t in turns:
            pipe.rpush(key, json.dumps(t.__dict__))
        # LTRIM keeps the last MAX_TURNS entries (LIFO cap).
        pipe.ltrim(key, -max_turns, -1)
        pipe.expire(key, settings.PUBLIC_ASK_SESSION_TTL_SECONDS)
        await pipe.execute()
    except Exception as exc:
        logger.warning("public_ask_session append_error=%s", exc)
