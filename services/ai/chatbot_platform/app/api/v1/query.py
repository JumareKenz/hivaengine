"""Public chat endpoints: REST + WebSocket (no auth — identified by chatbot slug)."""

import json
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, async_session
from fastapi import HTTPException
from app.core.redis_client import get_agent_redis
from app.models.chatbot import Chatbot, ChatbotStatus
from app.models.conversation import MessageRole
from app.models.document import Document
from app.schemas.chatbot import ChatbotPublicConfig
from app.schemas.conversation import AgentBlock, ChatRequest, ChatResponse
from app.services.conversation_manager import get_or_create_conversation, save_message
from app.services.rag_engine import query_chatbot

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])

# ── Translation middleware (lazy init) ────────────────────────────────────────

_translation_mw = None


def _get_translation_mw():
    global _translation_mw
    if _translation_mw is None:
        try:
            from shared.middleware.translation import TranslationMiddleware
            from app.core.config import settings
            from app.core.redis_client import get_agent_redis
            llm_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
            if llm_key:
                _translation_mw = TranslationMiddleware(
                    groq_api_key=llm_key,
                    redis_client=get_agent_redis(),
                )
        except Exception as exc:
            logger.warning("Translation middleware unavailable: %s", exc)
    return _translation_mw


async def _get_active_chatbot(slug: str, db: AsyncSession) -> Chatbot:
    result = await db.execute(
        select(Chatbot).where(Chatbot.slug == slug, Chatbot.status == ChatbotStatus.ACTIVE)
    )
    chatbot = result.scalar_one_or_none()
    if not chatbot:
        raise HTTPException(status_code=404, detail=f"Chatbot '{slug}' not found or not active")
    return chatbot



@router.get("/{slug}/config", response_model=ChatbotPublicConfig)
async def get_chatbot_config(slug: str, db: AsyncSession = Depends(get_db)):
    chatbot = await _get_active_chatbot(slug, db)
    return ChatbotPublicConfig(
        name=chatbot.name,
        slug=chatbot.slug,
        welcome_message=chatbot.welcome_message,
        brand_color=chatbot.brand_color,
    )


@router.get("/{slug}", response_class=HTMLResponse)
async def chat_page(slug: str, db: AsyncSession = Depends(get_db)):
    """Serve a standalone chat UI page for the given chatbot slug."""
    chatbot = await _get_active_chatbot(slug, db)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{chatbot.name}</title>
  <style>
    *{{box-sizing:border-box;margin:0;padding:0;}}
    body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f0f2f5;height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;}}
    #chat-container{{width:100%;max-width:680px;height:90vh;display:flex;flex-direction:column;background:#fff;border-radius:16px;box-shadow:0 8px 32px rgba(0,0,0,0.12);overflow:hidden;}}
    #chat-header{{background:{chatbot.brand_color};color:#fff;padding:18px 20px;font-size:17px;font-weight:600;}}
    #messages{{flex:1;overflow-y:auto;padding:20px;display:flex;flex-direction:column;gap:12px;}}
    .msg{{max-width:80%;padding:12px 16px;border-radius:12px;line-height:1.5;font-size:14px;}}
    .msg.user{{align-self:flex-end;background:{chatbot.brand_color};color:#fff;border-bottom-right-radius:3px;}}
    .msg.bot{{align-self:flex-start;background:#f0f2f5;color:#1a1a1a;border-bottom-left-radius:3px;}}
    .msg.typing{{opacity:0.6;font-style:italic;}}
    .citation{{font-size:11px;opacity:0.7;margin-top:6px;}}
    #input-area{{display:flex;gap:10px;padding:16px;border-top:1px solid #e5e7eb;}}
    #user-input{{flex:1;padding:12px 16px;border:1px solid #d1d5db;border-radius:24px;font-size:14px;outline:none;transition:border 0.2s;}}
    #user-input:focus{{border-color:{chatbot.brand_color};}}
    #send-btn{{padding:12px 22px;background:{chatbot.brand_color};color:#fff;border:none;border-radius:24px;font-size:14px;font-weight:600;cursor:pointer;transition:opacity 0.2s;}}
    #send-btn:disabled{{opacity:0.5;cursor:default;}}
  </style>
</head>
<body>
  <div id="chat-container">
    <div id="chat-header">{chatbot.name}</div>
    <div id="messages">
      <div class="msg bot">{chatbot.welcome_message}</div>
    </div>
    <div id="input-area">
      <input id="user-input" type="text" placeholder="Type a message…" autocomplete="off" />
      <button id="send-btn">Send</button>
    </div>
  </div>
  <script>
    var convId = null;
    var apiBase = window.location.origin + "/api/v1/chat/{chatbot.slug}";

    function addMsg(text, role, citations) {{
      var msgs = document.getElementById("messages");
      var div = document.createElement("div");
      div.className = "msg " + role;
      div.textContent = text;
      if (citations && citations.length) {{
        var cit = document.createElement("div");
        cit.className = "citation";
        cit.textContent = "Sources: " + citations.map(function(c){{return c.filename||"doc"}}).join(", ");
        div.appendChild(cit);
      }}
      msgs.appendChild(div);
      msgs.scrollTop = msgs.scrollHeight;
      return div;
    }}

    async function sendMessage() {{
      var input = document.getElementById("user-input");
      var btn = document.getElementById("send-btn");
      var text = input.value.trim();
      if (!text) return;
      input.value = "";
      btn.disabled = true;
      addMsg(text, "user");
      var typing = addMsg("…", "bot typing");
      try {{
        var body = {{message: text}};
        if (convId) body.conversation_id = convId;
        var res = await fetch(apiBase, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify(body)
        }});
        var data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Error");
        convId = data.conversation_id;
        typing.remove();
        addMsg(data.answer, "bot", data.citations);
      }} catch(e) {{
        typing.textContent = "Sorry, an error occurred. Please try again.";
        typing.classList.remove("typing");
      }}
      btn.disabled = false;
      input.focus();
    }}

    document.getElementById("send-btn").onclick = sendMessage;
    document.getElementById("user-input").onkeydown = function(e) {{
      if (e.key === "Enter" && !e.shiftKey) {{ e.preventDefault(); sendMessage(); }}
    }};
  </script>
</body>
</html>"""
    return HTMLResponse(content=html)


@router.post("/{slug}/conversations")
async def start_conversation(
    slug: str,
    external_user_id: Optional[str] = None,
    channel: str = "web",
    db: AsyncSession = Depends(get_db),
):
    chatbot = await _get_active_chatbot(slug, db)
    conv = await get_or_create_conversation(
        db, chatbot.id, external_user_id=external_user_id, channel=channel,
    )
    await db.commit()
    return {
        "conversation_id": str(conv.id),
        "chatbot_name": chatbot.name,
        "welcome_message": chatbot.welcome_message,
    }


@router.post("/{slug}", response_model=ChatResponse)
async def chat(
    slug: str,
    req: ChatRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    chatbot = await _get_active_chatbot(slug, db)

    session_id = request.headers.get("X-Session-ID") or str(uuid.uuid4())
    response.headers["X-Session-ID"] = session_id

    conv = await get_or_create_conversation(
        db, chatbot.id,
        conversation_id=req.conversation_id,
        external_user_id=req.external_user_id,
        channel=req.channel,
    )

    await save_message(db, conv.id, MessageRole.USER, req.message)

    redis = get_agent_redis()

    # ── Translation sandwich ──────────────────────────────────────────────────
    mw = _get_translation_mw()
    rag_result_holder: list = [None]

    # Translation session key resolution (priority order):
    #
    # 1. X-Session-ID header — used when the frontend holds a stable client-side
    #    session token (e.g. stored in localStorage) and calls the language-selection
    #    PUT endpoint with that same token before starting the conversation.
    # 2. conversation_id (conv.id) — stable within a conversation; used when the
    #    frontend uses conv.id as the language-selection session key (recommended),
    #    or when no X-Session-ID is sent at all.
    #
    # The two are tried in order: if language is stored under the header token it
    # takes priority; the middleware then persists it under conv.id for subsequent
    # turns (which may arrive without the header).
    _client_session_id = request.headers.get("X-Session-ID")
    translation_session_id = _client_session_id or str(conv.id)

    # If frontend used X-Session-ID for language selection but won't keep sending
    # the header, copy the stored language over to conv.id so it survives.
    if _client_session_id and _client_session_id != str(conv.id):
        _redis_for_copy = get_agent_redis()
        mw_tmp = _get_translation_mw()
        if mw_tmp and _redis_for_copy:
            try:
                _stored_lang, _is_locked = await mw_tmp._get_session_language(_client_session_id)
                if _stored_lang:
                    await mw_tmp._set_session_language(
                        str(conv.id), _stored_lang, locked=_is_locked
                    )
                    translation_session_id = str(conv.id)
            except Exception:
                pass  # non-critical — translation still works via client session

    async def _chatbot_service_fn(translated_msg: str) -> str:
        rag_result_holder[0] = await query_chatbot(
            db, chatbot, translated_msg,
            session_id=session_id, redis=redis,
            conversation_id=conv.id,
            channel=req.channel,
        )
        return rag_result_holder[0].answer

    if mw:
        tr = await mw.process(
            session_id=translation_session_id,
            user_message=req.message,
            service_fn=_chatbot_service_fn,
        )
        rag_result = rag_result_holder[0]
        final_answer = tr.response_translated
    else:
        rag_result = await query_chatbot(
            db, chatbot, req.message,
            session_id=session_id, redis=redis,
            conversation_id=conv.id,
            channel=req.channel,
        )
        final_answer = rag_result.answer

    assistant_msg = await save_message(
        db, conv.id, MessageRole.ASSISTANT, rag_result.answer,
        confidence_level=rag_result.confidence_level,
        confidence_score=rag_result.confidence_score,
        is_grounded=rag_result.is_grounded,
        citations_json={"citations": rag_result.citations} if rag_result.citations else None,
        retrieval_time_ms=rag_result.retrieval_time_ms,
        generation_time_ms=rag_result.generation_time_ms,
    )

    if rag_result.agent_data:
        try:
            ad = rag_result.agent_data
            await db.execute(
                text(
                    "UPDATE messages SET "
                    "agent_phase = :phase, "
                    "agent_confidence = :confidence, "
                    "danger_signs_json = CAST(:danger_signs AS jsonb), "
                    "protocol_cited = :protocol, "
                    "is_clinical = :is_clinical, "
                    "agent_mode = :mode "
                    "WHERE id = :msg_id"
                ),
                {
                    "phase": ad.get("phase"),
                    "confidence": ad.get("confidence"),
                    "danger_signs": json.dumps(ad.get("danger_signs", [])),
                    "protocol": ad.get("protocol_cited"),
                    "is_clinical": ad.get("is_clinical"),
                    "mode": ad.get("mode"),
                    "msg_id": str(assistant_msg.id),
                },
            )
        except Exception:
            pass

    await db.commit()

    doc_ids = list({c["document_id"] for c in rag_result.citations if c.get("source") != "agent"})
    filename_map: dict = {}
    if doc_ids:
        import uuid as _uuid
        doc_rows = await db.execute(
            select(Document.id, Document.filename).where(
                Document.id.in_([_uuid.UUID(d) for d in doc_ids])
            )
        )
        filename_map = {str(r[0]): r[1] for r in doc_rows.fetchall()}

    citations = []
    for c in rag_result.citations:
        citations.append({
            "document_id": c["document_id"],
            "filename": filename_map.get(c["document_id"], ""),
            "chunk_index": c["chunk_index"],
            "content_preview": c["content_preview"],
            "score": c["score"],
        })

    agent_block: Optional[AgentBlock] = None
    if rag_result.agent_data:
        ad = rag_result.agent_data
        agent_block = AgentBlock(
            mode=ad.get("mode", "passive"),
            phase=ad.get("phase"),
            confidence=ad.get("confidence"),
            danger_signs=ad.get("danger_signs", []),
            working_diagnosis=ad.get("working_diagnosis"),
            protocol_cited=ad.get("protocol_cited"),
            document_section=ad.get("document_section"),
            handover_note=ad.get("handover_note"),
            session_id=ad.get("session_id", session_id),
            turn_count=ad.get("turn_count", 0),
            is_clinical=bool(ad.get("is_clinical", False)),
            degraded=bool(ad.get("degraded", False)),
            degraded_reason=ad.get("degraded_reason"),
        )
    else:
        agent_block = AgentBlock(
            mode="passive",
            phase=None,
            confidence=None,
            danger_signs=[],
            working_diagnosis=None,
            protocol_cited=None,
            document_section=None,
            handover_note=None,
            session_id=session_id,
            turn_count=0,
            is_clinical=False,
        )

    return ChatResponse(
        conversation_id=conv.id,
        message_id=assistant_msg.id,
        answer=final_answer,
        confidence_level=rag_result.confidence_level,
        confidence_score=rag_result.confidence_score,
        is_grounded=rag_result.is_grounded,
        citations=citations,
        retrieval_time_ms=rag_result.retrieval_time_ms,
        generation_time_ms=rag_result.generation_time_ms,
        agent=agent_block,
    )


# ── P4-6: SSE streaming endpoint ─────────────────────────────────────────────

@router.post("/{slug}/stream")
async def chat_stream(
    slug: str,
    req: ChatRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Streaming chat via Server-Sent Events.  First token delivered <500ms.

    SSE event types:
      data: {"type": "token",  "token": "..."}        — incremental token
      data: {"type": "done",   "answer": "...",        — final assembled answer
               "confidence_level": "...", "citations": [...],
               "retrieval_time_ms": N, "generation_time_ms": N}
      data: {"type": "error",  "detail": "..."}
    """
    try:
        from sse_starlette.sse import EventSourceResponse  # type: ignore[import]
    except ImportError:
        raise HTTPException(
            status_code=501,
            detail="SSE not available — install sse-starlette",
        )

    chatbot = await _get_active_chatbot(slug, db)
    session_id = request.headers.get("X-Session-ID") or str(uuid.uuid4())
    redis = get_agent_redis()

    conv = await get_or_create_conversation(
        db, chatbot.id,
        conversation_id=req.conversation_id,
        external_user_id=req.external_user_id,
        channel=req.channel,
    )
    await save_message(db, conv.id, MessageRole.USER, req.message)
    await db.commit()

    async def _event_generator():
        import httpx
        import time as _time

        retrieval_start = _time.time()
        try:
            # Retrieval (non-streaming — fast, typically <200ms)
            from app.services.rag_engine import (
                hybrid_retrieve, compute_confidence, GROUNDED_SYSTEM_PROMPT,
                _generate_hyde_embedding, _translate_query_to_english,
            )
            from app.safety.query_classifier import classify_query
            from app.core.config import settings

            domain_kws = (chatbot.domain_keywords or {}).get("keywords", [])
            classification = classify_query(req.message, domain_kws)

            # Fast-path social turns
            if any([
                classification["is_greeting"],
                classification["is_thanks"],
                classification["is_acknowledgment"],
                classification["is_farewell"],
            ]):
                answer = chatbot.welcome_message or "Hello! How can I help you today?"
                yield {"data": json.dumps({"type": "token", "token": answer})}
                yield {"data": json.dumps({"type": "done", "answer": answer,
                                           "confidence_level": "HIGH",
                                           "citations": [],
                                           "retrieval_time_ms": 0,
                                           "generation_time_ms": 0})}
                return

            retrieval_query = await _translate_query_to_english(req.message)
            hyde_emb = await _generate_hyde_embedding(retrieval_query) if settings.ENABLE_HYDE else None
            chunks = await hybrid_retrieve(db, chatbot, retrieval_query,
                                           top_k=chatbot.top_k, hyde_embedding=hyde_emb)
            retrieval_ms = int((_time.time() - retrieval_start) * 1000)

            if not chunks:
                msg = chatbot.fallback_message or "I don't have enough information to answer that."
                yield {"data": json.dumps({"type": "token", "token": msg})}
                yield {"data": json.dumps({"type": "done", "answer": msg,
                                           "confidence_level": "NONE",
                                           "citations": [],
                                           "retrieval_time_ms": retrieval_ms,
                                           "generation_time_ms": 0})}
                return

            top_score = max(c.score for c in chunks)
            confidence_level, confidence_score = compute_confidence(top_score, chatbot)
            if confidence_level == "NONE":
                msg = chatbot.fallback_message or "I don't have enough information."
                yield {"data": json.dumps({"type": "token", "token": msg})}
                yield {"data": json.dumps({"type": "done", "answer": msg,
                                           "confidence_level": "NONE",
                                           "citations": [],
                                           "retrieval_time_ms": retrieval_ms,
                                           "generation_time_ms": 0})}
                return

            context_chunks = chunks[:settings.DEFAULT_MAX_CONTEXT_DOCS]
            context = "\n\n---\n\n".join(
                f"[{i}{' (' + c.section_heading + ')' if c.section_heading else ''}]\n{c.content}"
                for i, c in enumerate(context_chunks, 1)
            )
            system_prompt = GROUNDED_SYSTEM_PROMPT
            if chatbot.system_prompt:
                system_prompt = chatbot.system_prompt + "\n\n" + system_prompt
            lang = classification.get("detected_language", "en")
            if lang == "ha":
                system_prompt += "\n\nLANGUAGE: Respond entirely in Hausa."

            user_prompt = (
                f"RETRIEVED CONTEXT:\n{context}\n\n"
                f"USER QUESTION: {req.message}\n\n"
                "Based ONLY on the context above, answer helpfully."
            )

            # Streaming LLM call via httpx
            gen_start = _time.time()
            openrouter_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
            base = settings.OPENROUTER_BASE_URL.rstrip("/")
            endpoint = (f"{base}/chat/completions" if base.endswith("/v1")
                        else f"{base}/v1/chat/completions")
            payload = {
                "model": settings.OPENROUTER_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": chatbot.temperature,
                "max_tokens": settings.DEFAULT_MAX_RESPONSE_TOKENS,
                "stream": True,
            }

            full_answer = ""
            async with httpx.AsyncClient(timeout=60.0) as http_client:
                async with http_client.stream(
                    "POST", endpoint,
                    json=payload,
                    headers={"Authorization": f"Bearer {openrouter_key}",
                             "Content-Type": "application/json"},
                ) as resp:
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        try:
                            chunk_data = json.loads(raw)
                            token = (chunk_data.get("choices", [{}])[0]
                                     .get("delta", {}).get("content", ""))
                            if token:
                                full_answer += token
                                yield {"data": json.dumps({"type": "token", "token": token})}
                        except json.JSONDecodeError:
                            pass

            gen_ms = int((_time.time() - gen_start) * 1000)

            citations = [
                {
                    "document_id": str(c.document_id),
                    "chunk_index": c.chunk_index,
                    "content_preview": c.content[:200],
                    "score": round(c.score, 3),
                }
                for c in chunks[:5]
            ]
            yield {"data": json.dumps({
                "type": "done",
                "answer": full_answer,
                "confidence_level": confidence_level,
                "confidence_score": round(confidence_score, 3),
                "citations": citations,
                "retrieval_time_ms": retrieval_ms,
                "generation_time_ms": gen_ms,
            })}

            # Persist assistant message
            async with async_session() as _save_db:
                await save_message(
                    _save_db, conv.id, MessageRole.ASSISTANT, full_answer,
                    confidence_level=confidence_level,
                    confidence_score=confidence_score,
                    is_grounded=True,
                    citations_json={"citations": citations} if citations else None,
                    retrieval_time_ms=retrieval_ms,
                    generation_time_ms=gen_ms,
                )
                await _save_db.commit()

        except Exception as exc:
            logger.error("stream_error slug=%s error=%s", slug, exc)
            yield {"data": json.dumps({"type": "error", "detail": str(exc)[:200]})}

    return EventSourceResponse(_event_generator())


@router.websocket("/{slug}/ws")
async def chat_ws(websocket: WebSocket, slug: str):
    """WebSocket streaming chat endpoint."""
    await websocket.accept()

    async with async_session() as db:
        try:
            chatbot = await _get_active_chatbot(slug, db)
        except HTTPException:
            await websocket.close(code=4004, reason="Chatbot not found or inactive")
            return

        conv = None

        try:
            while True:
                data = await websocket.receive_text()
                try:
                    msg = json.loads(data)
                except json.JSONDecodeError:
                    msg = {"message": data}

                user_message = msg.get("message", "").strip()
                if not user_message:
                    await websocket.send_json({"error": "Empty message"})
                    continue

                conv_id = msg.get("conversation_id")
                conv_uuid = uuid.UUID(conv_id) if conv_id else (conv.id if conv else None)

                conv = await get_or_create_conversation(
                    db, chatbot.id, conversation_id=conv_uuid,
                    external_user_id=msg.get("external_user_id"),
                )
                await save_message(db, conv.id, MessageRole.USER, user_message)

                # Stream-style: send typing indicator, then full response
                await websocket.send_json({"type": "typing", "conversation_id": str(conv.id)})

                # ── Translation sandwich (same as REST handler) ───────────────
                ws_mw = _get_translation_mw()
                ws_rag_holder: list = [None]

                ws_channel = msg.get("channel", "web")

                async def _ws_service_fn(translated_msg: str) -> str:
                    ws_rag_holder[0] = await query_chatbot(
                        db, chatbot, translated_msg,
                        conversation_id=conv.id,
                        channel=ws_channel,
                    )
                    return ws_rag_holder[0].answer

                if ws_mw:
                    ws_tr = await ws_mw.process(
                        session_id=str(conv.id),
                        user_message=user_message,
                        service_fn=_ws_service_fn,
                    )
                    rag_result = ws_rag_holder[0]
                    ws_final_answer = ws_tr.response_translated
                else:
                    rag_result = await query_chatbot(
                        db, chatbot, user_message,
                        conversation_id=conv.id,
                        channel=ws_channel,
                    )
                    ws_final_answer = rag_result.answer

                await save_message(
                    db, conv.id, MessageRole.ASSISTANT, rag_result.answer,
                    confidence_level=rag_result.confidence_level,
                    confidence_score=rag_result.confidence_score,
                    is_grounded=rag_result.is_grounded,
                    citations_json={"citations": rag_result.citations} if rag_result.citations else None,
                    retrieval_time_ms=rag_result.retrieval_time_ms,
                    generation_time_ms=rag_result.generation_time_ms,
                )
                await db.commit()

                await websocket.send_json({
                    "type": "response",
                    "conversation_id": str(conv.id),
                    "answer": ws_final_answer,
                    "confidence_level": rag_result.confidence_level,
                    "confidence_score": rag_result.confidence_score,
                    "is_grounded": rag_result.is_grounded,
                    "citations": rag_result.citations,
                })

        except WebSocketDisconnect:
            logger.info("WebSocket disconnected for chatbot %s", slug)
