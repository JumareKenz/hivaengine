"""HivaLink backend — proxies to admin_chat's already-metered platform API
(POST /api/v2/platform/query, X-API-Key auth, require_platform_api_key).

Known gap, not solved here: HivaLink's UniversalQueryRequest takes an optional
connection_id (which HIVA org this query targets, when an org has more than one).
LibreChat's chat-completions request has no field for it. For now we rely on
connection_id being resolvable server-side from the API key alone (single-connection
orgs — the common case); a multi-connection org must currently pick a connection some
other way before reaching LibreChat. Revisit if/when a UI-level connection picker is
built (see the "features LibreChat doesn't have" follow-up — likely needs a small
LibreChat-side UI patch, not something this adapter alone can express).
"""

import httpx

from app.config import settings


async def query(*, api_key: str, question: str, session_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{settings.ADMIN_CHAT_BASE_URL}/api/v2/platform/query",
                headers={"X-API-Key": api_key},
                json={"query": question, "session_id": session_id, "narrate": True},
            )
    except httpx.RequestError:
        # admin_chat unreachable — see hiva_assistant.py's identical fix for why this must not
        # propagate as an unhandled exception (a live smoke test surfaced it as a raw 500).
        return "HivaLink is temporarily unavailable. Please try again shortly."
    if resp.status_code == 402:
        return "Your organization's HIVA Intelligence Unit balance is insufficient for this request."
    if resp.status_code == 401 or resp.status_code == 403:
        return "This HIVA API key is not authorized for HivaLink."
    resp.raise_for_status()
    data = resp.json()
    return (
        data.get("answer")
        or data.get("explanation")
        # `success: false` responses (e.g. no DB connection registered yet) carry the useful
        # message in `error`, not `answer`/`explanation` — surface it instead of a bare
        # "No answer returned." (found via a real end-to-end test against a fresh org).
        or data.get("error")
        or "No answer returned."
    )
