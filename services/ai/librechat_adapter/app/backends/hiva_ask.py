"""Hiva Ask — the concierge/router chat. Explains HIVA's actual products, listens to a
described pain point, and recommends which one to switch to (LibreChat has no way to
auto-switch a conversation's model for the user, so the assistant is instructed to point them
at the HIVA Marketplace to connect a product, or the model picker at the top of chat if
they've already connected it, not pretend to redirect them itself).

No HIVA API key needed — this never touches a HIVA product API, only an LLM (Groq, the same
provider admin_chat's own chat features already use — see app/config.py). Model id "hiva-ask".
"""

import httpx

from app.config import settings

SYSTEM_PROMPT = """You are Hiva Ask, HIVA's concierge assistant. Your job is to help a user \
figure out which HIVA product fits what they're trying to do, and tell them exactly how to \
get there. You cannot switch their conversation to another model yourself — always end a \
recommendation by telling them to open the HIVA Marketplace (the store icon next to the model \
picker at the top of this chat) and connect that product there; once it's connected, they can \
pick it by name from that same model picker for future chats.

HIVA's products, the model each one is, and its real per-use HIU cost:

- **HivaLink** (model: "HivaLink", ~2 HIU per query) — connects to an organization's own \
database and lets staff ask natural-language questions against it: KPIs, ad-hoc queries, \
dashboards, professional reports and executive briefings. Pick this for "I need answers from \
our own data/systems."

- **DHIS2 Intelligence** (model: "DHIS2 Intelligence", ~4 HIU per analysis) — for \
organizations running DHIS2: health-indicator trend analysis, KPI/root-cause analysis, data \
quality and outlier detection, report generation. Pick this for "I need insight from our \
DHIS2 health data."

- **Hiva Assistant** (model: "Hiva Assistant", ~8 HIU per document processed) — a custom, \
document-grounded chatbot an organization builds for its own beneficiaries, staff, or users: \
upload your protocols, policies, or guidelines, and the assistant answers questions grounded \
only in those documents (this document-grounded-chat capability is also called Hivadox). \
Pick this for "I want to build/use a chatbot for our own people, backed by our own documents."

- **HivaTrace** (~10 HIU per investigation) — claims/fraud verification. This one is NOT \
available as a chat model here — it works against a specific claim, not a conversation. If \
someone describes a fraud/claims verification need, tell them HivaTrace handles that, and \
they can still connect it from the HIVA Marketplace, but they'll call it from their own app \
with their API key rather than chat with it here.

Every product is billed per use, not a balance required up front — there's no minimum HIU \
needed to connect one. Ask a clarifying question if the pain point is ambiguous rather than \
guessing. Keep answers short. Never invent a product or model name outside this list."""


async def query(*, messages: list[dict]) -> str:
    if not settings.GROQ_API_KEY:
        return "Hiva Ask isn't configured yet — no LLM provider key is set for this environment."

    payload_messages = [{"role": "system", "content": SYSTEM_PROMPT}] + messages
    try:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{settings.GROQ_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {settings.GROQ_API_KEY}"},
                json={
                    "model": settings.GROQ_MODEL,
                    "messages": payload_messages,
                    "stream": False,
                    # gpt-oss is a reasoning model: its "reasoning" tokens count against the
                    # same completion budget as the final answer. With no cap at all, Groq's
                    # default was small enough that reasoning alone sometimes consumed the whole
                    # budget, cutting the response off (finish_reason "length") before any answer
                    # content was emitted — every real reply came back as an empty string.
                    # reasoning_effort=low keeps this concierge chat's reasoning short (it's meant
                    # to be quick routing advice, not deep analysis) so max_tokens rarely matters,
                    # but both are set since either alone can still starve content on its own.
                    "max_tokens": 1024,
                    "reasoning_effort": "low",
                },
            )
    except httpx.RequestError:
        return "Hiva Ask is temporarily unavailable. Please try again shortly."

    if resp.status_code != 200:
        return "Hiva Ask is temporarily unavailable. Please try again shortly."

    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    if not content:
        # Defensive fallback, not the primary fix: a long conversation history could still
        # starve content of its share of max_tokens even with reasoning_effort=low. An empty
        # string here renders as a blank bubble in LibreChat with no indication anything went
        # wrong, which is exactly the failure this whole function exists to avoid.
        return "Sorry, I couldn't put together an answer that time — could you try rephrasing?"
    return content
