"""Hiva Assistant backend — proxies to chatbot_platform's public, unauthenticated
per-chatbot widget route (POST /api/v1/chat/{slug}), already metered against the
chatbot's owning org via chatbot.organization_id (see rag_engine._debit_chat_hiu).

The model id is "hiva-assistant:<slug>:<name>" — the slug selects which org's assistant to
talk to. Chatting itself carries no API key at all (it's the same route the embeddable
widget uses); but listing an org's assistants (list_org_chatbots, for the model dropdown)
and creating a new one (create_and_activate, from the client's "Create Assistant" panel —
see api/server/routes/hiva.js in the vendored LibreChat fork) both need a real
"chatbots"-scoped HIVA API key, forwarded the same way HivaLink/DHIS2 already do.
"""

import re

import httpx

from app.config import settings


class HivaPermissionError(Exception):
    pass


class HivaInsufficientBalanceError(Exception):
    pass


class HivaQuotaExceededError(Exception):
    pass


def _slugify(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "assistant"


def parse_slug(model: str) -> str:
    """model is 'hiva-assistant:<slug>:<name>' — slug is the second segment. Split with
    maxsplit so a slug that itself contains ':' (shouldn't, but slugs are otherwise
    unconstrained) still parses correctly rather than swallowing the name suffix too."""
    parts = model.split(":", 2)
    if len(parts) < 2 or not parts[1]:
        raise ValueError(f"Malformed Hiva Assistant model id: {model!r}")
    return parts[1]


async def list_org_chatbots(*, api_key: str) -> list[str]:
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.get(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chatbots",
            headers={"X-API-Key": api_key},
            params={"status": "active", "page_size": 100},
        )
    if resp.status_code != 200:
        return []
    items = resp.json().get("items", [])
    return [f"hiva-assistant:{c['slug']}:{_slugify(c['name'])}" for c in items]


async def create_and_activate(*, api_key: str, name: str, instructions: str | None) -> dict:
    """Creates a chatbot_platform Chatbot (DRAFT by default) and immediately activates it,
    so it's chattable right away rather than leaving the user with an extra manual step."""
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        create_resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chatbots",
            headers={"X-API-Key": api_key},
            json={"name": name, "system_prompt": instructions},
        )
    if create_resp.status_code == 403:
        raise HivaPermissionError("This HIVA API key is not authorized to create Hiva Assistants (needs 'chatbots' scope).")
    if create_resp.status_code == 402:
        raise HivaInsufficientBalanceError("Insufficient HIU balance to create a new Hiva Assistant.")
    if create_resp.status_code == 429:
        raise HivaQuotaExceededError(create_resp.json().get("detail", "Chatbot quota reached for this organization."))
    create_resp.raise_for_status()
    chatbot = create_resp.json()

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        activate_resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chatbots/{chatbot['id']}/activate",
            headers={"X-API-Key": api_key},
        )
    activate_resp.raise_for_status()
    return {"slug": chatbot["slug"], "name": chatbot["name"], "model": f"hiva-assistant:{chatbot['slug']}:{_slugify(chatbot['name'])}"}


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
