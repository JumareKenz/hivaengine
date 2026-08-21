"""DHIS2 Intelligence backend — proxies to admin_chat's portal chat API
(POST /api/v1/portal/chat/query, X-API-Key auth via require_org_member_scoped("dhis2")).

Connection selection (the piece flagged as unsolved when this adapter was first built):
DHIS2's chat route requires a connection_id — which DHIS2 instance a query targets — and an
OpenAI chat-completions request has no field for that. Solved here without touching
LibreChat's own source at all: LibreChat's custom-endpoints config already supports
`models.fetch: true`, which calls this adapter's own GET /v1/models with the user's API key
as a Bearer token (see packages/api/src/endpoints/models.ts in LibreChat's source — it falls
back to `Authorization: Bearer {apiKey}` whenever the endpoint config doesn't set its own
Authorization header). So the "connection picker" IS the model dropdown: main.py's
list_models(), when called for the DHIS2 endpoint, lists that org's actual connections as
one synthetic model id each (dhis2:<connection_id>:<sanitized-display-name>), and the user
just picks their DHIS2 connection the same way they'd pick a model.
"""

import re

import httpx

from app.config import settings


def _slugify(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "connection"


async def list_connection_models(*, api_key: str) -> list[str]:
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.get(
            f"{settings.ADMIN_CHAT_BASE_URL}/api/v1/portal/connection/dhis2",
            headers={"X-API-Key": api_key},
        )
    if resp.status_code != 200:
        return []
    connections = resp.json()
    return [f"dhis2:{c['id']}:{_slugify(c['display_name'])}" for c in connections]


def parse_connection_id(model: str) -> str:
    """model is 'dhis2:<connection_id>:<slug>' — connection_id is the second segment.
    Split with maxsplit so a connection_id that itself contains ':' (shouldn't, but DB ids
    are opaque strings) still parses correctly rather than truncating at the wrong colon."""
    parts = model.split(":", 2)
    if len(parts) < 2 or not parts[1]:
        raise ValueError(f"Malformed DHIS2 model id: {model!r}")
    return parts[1]


async def query(*, api_key: str, connection_id: str, question: str, session_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{settings.ADMIN_CHAT_BASE_URL}/api/v1/portal/chat/query",
                headers={"X-API-Key": api_key},
                json={"connection_id": connection_id, "query": question, "session_id": session_id, "narrate": True},
            )
    except httpx.RequestError:
        # admin_chat unreachable — see hiva_assistant.py's identical fix for why this must not
        # propagate as an unhandled exception (a live smoke test surfaced it as a raw 500).
        return "DHIS2 Intelligence is temporarily unavailable. Please try again shortly."
    if resp.status_code == 402:
        return "Your organization's HIVA Intelligence Unit balance is insufficient for this request."
    if resp.status_code in (401, 403):
        return "This HIVA API key is not authorized for DHIS2 Intelligence."
    if resp.status_code == 404:
        return "That DHIS2 connection no longer exists. Please reselect a model/connection."
    resp.raise_for_status()
    data = resp.json()
    return data.get("answer") or (data.get("error") and f"Error: {data['error']}") or "No answer returned."
