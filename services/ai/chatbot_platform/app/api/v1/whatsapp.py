"""
WhatsApp Business Cloud API webhook — Port 8400.

GET  /api/v1/whatsapp/webhook  →  Meta verification challenge (one-time setup)
POST /api/v1/whatsapp/webhook  →  Incoming message handler

Design notes
────────────
• Meta requires a 200 response within ~5 s or it retries (causing duplicate messages).
  The POST handler therefore returns 200 immediately and processes the payload in a
  FastAPI BackgroundTask using its own DB session (not the request-scoped one).

• HMAC verification via X-Hub-Signature-256 is enforced when WHATSAPP_APP_SECRET is
  set. Leave it empty only in local dev.

• Only "text" message types are handled. Other types (image, audio, sticker, etc.)
  receive a polite fallback reply. Voice notes will be handled when the voice service
  integration is wired in a future phase.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import PlainTextResponse

from app.core.config import settings
from app.core.database import async_session
from app.core.redis_client import get_agent_redis
from app.services.whatsapp_admin import clear_admin_state, handle_admin_message, start_admin_flow
from app.services.whatsapp_client import download_media, mark_read, react, send_text, verify_signature
from app.services.whatsapp_router import ADMIN_SLUG, resolve_chatbot
from app.services.whatsapp_voice import transcribe_whatsapp_audio

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])

_UNSUPPORTED_TYPE_REPLY = (
    "Hi! I can only handle text and voice messages at the moment. "
    "Please type or record your question and I'll be happy to help."
)
_SERVICE_ERROR_REPLY = (
    "Sorry, something went wrong on our end. Please try again in a moment."
)
_VOICE_UNCLEAR_REPLY = (
    "I couldn't make out what you said. Please try recording again in a quieter "
    "spot, or type your question."
)


# ── Webhook verification (GET) ────────────────────────────────────────────────

@router.get("/webhook")
async def verify_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    """
    Meta calls this URL once when you register the webhook in the developer portal.
    It expects the raw challenge string back as a plain-text response body (not JSON).
    """
    if (
        hub_mode == "subscribe"
        and hub_verify_token
        and hub_verify_token == settings.WHATSAPP_VERIFY_TOKEN
        and hub_challenge
    ):
        logger.info("WhatsApp webhook verified successfully")
        return PlainTextResponse(content=hub_challenge, status_code=200)

    logger.warning(
        "WhatsApp webhook verification failed: mode=%s token_match=%s",
        hub_mode,
        hub_verify_token == settings.WHATSAPP_VERIFY_TOKEN,
    )
    from fastapi import HTTPException
    raise HTTPException(status_code=403, detail="Verification failed")


# ── Incoming message handler (POST) ──────────────────────────────────────────

@router.post("/webhook", status_code=200)
async def receive_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
):
    """
    Receive WhatsApp messages from Meta.

    Returns 200 immediately — actual processing runs in a background task with
    its own database session to avoid holding the request session open.
    """
    raw_body = await request.body()

    # HMAC check — skipped when APP_SECRET is not configured (dev mode)
    if settings.WHATSAPP_APP_SECRET:
        sig = request.headers.get("X-Hub-Signature-256", "")
        if not verify_signature(raw_body, sig, settings.WHATSAPP_APP_SECRET):
            logger.warning(
                "WhatsApp webhook: HMAC mismatch from %s — request dropped",
                request.client.host if request.client else "unknown",
            )
            # Return 200 to prevent Meta from retrying a forged/replayed request
            return {"status": "ok"}

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        logger.debug("WhatsApp webhook: non-JSON body ignored")
        return {"status": "ok"}

    # Validate it is actually a WhatsApp Business Platform event
    if data.get("object") != "whatsapp_business_account":
        return {"status": "ok"}

    background_tasks.add_task(_process_payload, data)
    return {"status": "ok"}


# ── Background processor ──────────────────────────────────────────────────────

async def _process_payload(data: dict[str, Any]) -> None:
    """
    Parse the Meta webhook payload and respond to the sender.

    Uses its own async_session so it is independent of the request lifecycle.
    All exceptions are caught — an unhandled error must never propagate and
    cause a silent retry storm from Meta.
    """
    try:
        entry = data.get("entry", [{}])[0]
        changes = entry.get("changes", [{}])[0]
        value = changes.get("value", {})

        # Meta also sends "statuses" updates (delivered, read receipts).
        # We only care about inbound "messages".
        messages = value.get("messages")
        if not messages:
            return

        msg = messages[0]
        wa_id: str = msg.get("from", "").strip()
        msg_id: str = msg.get("id", "")
        msg_type: str = msg.get("type", "")

        if not wa_id:
            return

        # Credentials are required to send a reply
        token = settings.WHATSAPP_ACCESS_TOKEN
        phone_id = settings.WHATSAPP_PHONE_NUMBER_ID
        if not token or not phone_id:
            logger.error(
                "WhatsApp: WHATSAPP_ACCESS_TOKEN or WHATSAPP_PHONE_NUMBER_ID not configured"
            )
            return

        # Mark as read — best-effort, never blocks response
        if msg_id:
            await mark_read(phone_id, msg_id, token)

        # ── Message body extraction ──────────────────────────────────────────
        # Text and voice messages both resolve to `user_text`; voice notes are
        # transcribed on Port 8500 before they enter the rest of the pipeline.
        user_text: str = ""

        if msg_type == "text":
            user_text = msg.get("text", {}).get("body", "").strip()

        elif msg_type in ("audio", "voice"):
            media = msg.get(msg_type, {}) or {}
            media_id = media.get("id", "")
            mime_type = media.get("mime_type", "audio/ogg")

            if not media_id:
                await send_text(phone_id, wa_id, _VOICE_UNCLEAR_REPLY, token)
                return

            # Show 🎤 reaction while STT runs — best effort
            if msg_id:
                await react(phone_id, wa_id, msg_id, "🎤", token)

            download = await download_media(media_id, token)
            if not download:
                if msg_id:
                    await react(phone_id, wa_id, msg_id, "", token)
                await send_text(phone_id, wa_id, _SERVICE_ERROR_REPLY, token)
                return

            audio_bytes, detected_mime = download
            transcript = await transcribe_whatsapp_audio(
                audio_bytes, mime_type=detected_mime or mime_type,
            )

            if msg_id:
                await react(phone_id, wa_id, msg_id, "", token)

            if not transcript:
                await send_text(phone_id, wa_id, _VOICE_UNCLEAR_REPLY, token)
                return

            # Echo the transcript so the user can confirm what was heard — but
            # suppress it when the user is in the admin password step so spoken
            # passwords are never written to their WhatsApp history.
            echo_suppressed = False
            try:
                _redis_probe = get_agent_redis()
                if _redis_probe is not None:
                    from app.services.whatsapp_admin import _STEP_KEY, _rget as _admin_rget
                    _admin_step = await _admin_rget(_redis_probe, _STEP_KEY(wa_id))
                    if _admin_step == "enter_password":
                        echo_suppressed = True
            except Exception:
                pass

            if not echo_suppressed:
                await send_text(
                    phone_id, wa_id,
                    f"🎤 _I heard:_ \"{transcript}\"",
                    token,
                )
            user_text = transcript

        else:
            await send_text(phone_id, wa_id, _UNSUPPORTED_TYPE_REPLY, token)
            return

        if not user_text:
            return

        redis = get_agent_redis()

        # If user is in admin flow, handle entirely without a DB session
        from app.services.whatsapp_router import is_reset_command

        if redis:
            from app.services.whatsapp_admin import _STEP_KEY, _rget as _admin_rget
            admin_step = await _admin_rget(redis, _STEP_KEY(wa_id))
            if admin_step:
                if is_reset_command(user_text.strip()):
                    await clear_admin_state(wa_id, redis)
                    # Fall through to normal reset / menu flow below
                else:
                    reply = await handle_admin_message(
                        wa_id, user_text, redis,
                        msg_id=msg_id, phone_id=phone_id, token=token,
                    )
                    await send_text(phone_id, wa_id, reply, token)
                    return

        async with async_session() as db:
            await _handle_text(wa_id, user_text, msg_id, phone_id, token, db, redis)

    except Exception:
        logger.exception("WhatsApp _process_payload unhandled error")


async def _handle_text(
    wa_id: str,
    user_text: str,
    msg_id: str,
    phone_id: str,
    token: str,
    db,
    redis,
) -> None:
    """
    Route the message, call the RAG pipeline, and send the reply.
    Separated from _process_payload so it can be tested independently.
    """
    from sqlalchemy import select

    from app.models.chatbot import Chatbot, ChatbotStatus
    from app.models.conversation import MessageRole
    from app.services.conversation_manager import get_or_create_conversation, save_message
    from app.services.rag_engine import query_chatbot

    # ── Resolve chatbot ───────────────────────────────────────────────────────
    slug, reply_override = await resolve_chatbot(
        wa_id=wa_id,
        text=user_text,
        db=db,
        redis=redis,
        ttl=settings.WHATSAPP_SESSION_TTL_SECONDS,
        clinical_slug=settings.WHATSAPP_CLINICAL_CHATBOT_SLUG,
    )

    # Menu text or routing confirmation — send directly, no RAG call needed
    if reply_override:
        # If user just picked Admin, clear any stale admin state then start the flow
        if slug == ADMIN_SLUG:
            await clear_admin_state(wa_id, redis)
            reply = await start_admin_flow(wa_id, redis)
            await send_text(phone_id, wa_id, reply, token)
        else:
            await send_text(phone_id, wa_id, reply_override, token)
        return

    if slug == ADMIN_SLUG:
        # Routing state is __admin__ but no reply_override — start the flow fresh
        reply = await start_admin_flow(wa_id, redis)
        await send_text(phone_id, wa_id, reply, token)
        return

    if not slug:
        # resolve_chatbot returned (None, None) — treated as a silent drop
        return

    # ── Fetch chatbot record ──────────────────────────────────────────────────
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.slug == slug,
            Chatbot.status == ChatbotStatus.ACTIVE,
        )
    )
    chatbot = result.scalar_one_or_none()

    if not chatbot:
        logger.warning("WhatsApp: slug '%s' resolved but not found/active in DB", slug)
        # Clear stale routing so the user gets the menu next time
        try:
            if redis:
                await redis.delete(f"hiva:wa:routing:{wa_id}")
        except Exception:
            pass
        await send_text(
            phone_id, wa_id,
            "This assistant is temporarily unavailable. "
            "Reply *menu* to see other options.",
            token,
        )
        return

    # ── Conversation continuity ───────────────────────────────────────────────
    # external_user_id = "wa:{phone}" → one persistent thread per user per chatbot
    conv = await get_or_create_conversation(
        db,
        chatbot.id,
        external_user_id=f"wa:{wa_id}",
        channel="whatsapp",
    )
    await save_message(db, conv.id, MessageRole.USER, user_text)

    # ── RAG pipeline ──────────────────────────────────────────────────────────
    # Show ⏳ reaction while processing — best-effort, never blocks the reply
    if msg_id:
        await react(phone_id, wa_id, msg_id, "⏳", token)

    try:
        rag_result = await query_chatbot(
            db,
            chatbot,
            user_text,
            session_id=f"wa:{wa_id}",
            redis=redis,
            conversation_id=conv.id,
            channel="whatsapp",
        )
    except Exception as exc:
        logger.error("WhatsApp RAG pipeline error for slug '%s': %s", slug, exc)
        if msg_id:
            await react(phone_id, wa_id, msg_id, "", token)
        await send_text(phone_id, wa_id, _SERVICE_ERROR_REPLY, token)
        return

    await save_message(
        db,
        conv.id,
        MessageRole.ASSISTANT,
        rag_result.answer,
        confidence_level=rag_result.confidence_level,
        confidence_score=rag_result.confidence_score,
        is_grounded=rag_result.is_grounded,
        citations_json={"citations": rag_result.citations} if rag_result.citations else None,
        retrieval_time_ms=rag_result.retrieval_time_ms,
        generation_time_ms=rag_result.generation_time_ms,
    )
    await db.commit()

    # Remove ⏳ reaction, then send the answer
    if msg_id:
        await react(phone_id, wa_id, msg_id, "", token)
    await send_text(phone_id, wa_id, rag_result.answer, token)
