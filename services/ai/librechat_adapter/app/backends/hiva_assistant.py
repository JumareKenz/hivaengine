"""Hiva Assistant backend — proxies to chatbot_platform's public, unauthenticated
per-chatbot widget route (POST /api/v1/chat/{slug}), already metered against the
chatbot's owning org via chatbot.organization_id (see rag_engine._debit_chat_hiu).

The model id is "hiva-assistant:<slug>" — the slug selects which org's assistant to talk
to, since this route carries no API key at all (it's the same route the embeddable widget
uses). LibreChat's `user` field (its own conversation id) is forwarded as our X-Session-ID
so a multi-turn LibreChat conversation maps onto one HIVA conversation.
"""

import httpx

from app.config import settings


async def query(*, slug: str, question: str, session_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chat/{slug}",
                headers={"X-Session-ID": session_id},
                json={"message": question, "channel": "librechat"},
            )
    except httpx.RequestError:
        # chatbot_platform unreachable (down, DNS failure, timeout) — a live smoke test of
        # this adapter surfaced that this previously propagated as an unhandled exception,
        # returning a raw 500 to LibreChat instead of a readable chat message.
        return "Hiva Assistant is temporarily unavailable. Please try again shortly."
    if resp.status_code == 404:
        return f"No Hiva Assistant found for '{slug}'."
    resp.raise_for_status()
    return resp.json()["answer"]
