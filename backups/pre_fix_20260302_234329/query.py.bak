"""Public chat endpoints: REST + WebSocket (no auth — identified by chatbot slug)."""

import json
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, async_session
from app.models.chatbot import Chatbot, ChatbotStatus
from app.models.conversation import MessageRole
from app.models.document import Document
from app.schemas.chatbot import ChatbotPublicConfig
from app.schemas.conversation import ChatRequest, ChatResponse
from app.services.conversation_manager import get_or_create_conversation, save_message
from app.services.rag_engine import query_chatbot

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])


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
    db: AsyncSession = Depends(get_db),
):
    chatbot = await _get_active_chatbot(slug, db)

    # Get or create conversation
    conv = await get_or_create_conversation(
        db, chatbot.id,
        conversation_id=req.conversation_id,
        external_user_id=req.external_user_id,
        channel=req.channel,
    )

    # Save user message
    await save_message(db, conv.id, MessageRole.USER, req.message)

    # Run RAG pipeline
    rag_result = await query_chatbot(db, chatbot, req.message)

    # Save assistant message
    assistant_msg = await save_message(
        db, conv.id, MessageRole.ASSISTANT, rag_result.answer,
        confidence_level=rag_result.confidence_level,
        confidence_score=rag_result.confidence_score,
        is_grounded=rag_result.is_grounded,
        citations_json={"citations": rag_result.citations} if rag_result.citations else None,
        retrieval_time_ms=rag_result.retrieval_time_ms,
        generation_time_ms=rag_result.generation_time_ms,
    )

    await db.commit()

    # Resolve document filenames for citations
    doc_ids = list({c["document_id"] for c in rag_result.citations})
    filename_map: dict = {}
    if doc_ids:
        import uuid as _uuid
        doc_rows = await db.execute(
            select(Document.id, Document.filename).where(
                Document.id.in_([_uuid.UUID(d) for d in doc_ids])
            )
        )
        filename_map = {str(r[0]): r[1] for r in doc_rows.fetchall()}

    # Build citation response objects
    citations = []
    for c in rag_result.citations:
        citations.append({
            "document_id": c["document_id"],
            "filename": filename_map.get(c["document_id"], ""),
            "chunk_index": c["chunk_index"],
            "content_preview": c["content_preview"],
            "score": c["score"],
        })

    return ChatResponse(
        conversation_id=conv.id,
        message_id=assistant_msg.id,
        answer=rag_result.answer,
        confidence_level=rag_result.confidence_level,
        confidence_score=rag_result.confidence_score,
        is_grounded=rag_result.is_grounded,
        citations=citations,
        retrieval_time_ms=rag_result.retrieval_time_ms,
        generation_time_ms=rag_result.generation_time_ms,
    )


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

                rag_result = await query_chatbot(db, chatbot, user_message)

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
                    "answer": rag_result.answer,
                    "confidence_level": rag_result.confidence_level,
                    "confidence_score": rag_result.confidence_score,
                    "is_grounded": rag_result.is_grounded,
                    "citations": rag_result.citations,
                })

        except WebSocketDisconnect:
            logger.info("WebSocket disconnected for chatbot %s", slug)
