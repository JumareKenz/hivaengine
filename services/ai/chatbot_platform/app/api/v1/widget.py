"""Widget embed endpoints (Public)."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.chatbot import Chatbot, ChatbotStatus

router = APIRouter(prefix="/widget", tags=["widget"])


EMBED_JS_TEMPLATE = """
(function() {{
  var config = {{
    slug: "{slug}",
    name: "{name}",
    brandColor: "{brand_color}",
    welcomeMessage: "{welcome_message}",
    apiBase: window.location.origin + "/api/v1"
  }};

  var container = document.createElement("div");
  container.id = "hiva-chatbot-widget";
  container.style.cssText = "position:fixed;bottom:20px;right:20px;z-index:9999;";

  var btn = document.createElement("button");
  btn.innerHTML = "&#128172;";
  btn.style.cssText = "width:60px;height:60px;border-radius:50%;border:none;background:" + config.brandColor + ";color:white;font-size:24px;cursor:pointer;box-shadow:0 4px 12px rgba(0,0,0,0.15);";
  btn.onclick = function() {{
    var iframe = document.getElementById("hiva-chat-iframe");
    if (iframe) {{
      iframe.style.display = iframe.style.display === "none" ? "block" : "none";
    }} else {{
      iframe = document.createElement("iframe");
      iframe.id = "hiva-chat-iframe";
      iframe.src = config.apiBase.replace("/api/v1", "") + "/chat/" + config.slug + "/embed";
      iframe.style.cssText = "width:380px;height:520px;border:none;border-radius:12px;box-shadow:0 8px 32px rgba(0,0,0,0.2);position:absolute;bottom:70px;right:0;";
      container.appendChild(iframe);
    }}
  }};

  container.appendChild(btn);
  document.body.appendChild(container);
}})();
"""


async def _get_active_chatbot(slug: str, db: AsyncSession) -> Chatbot:
    result = await db.execute(
        select(Chatbot).where(Chatbot.slug == slug, Chatbot.status == ChatbotStatus.ACTIVE)
    )
    chatbot = result.scalar_one_or_none()
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found or inactive")
    return chatbot


@router.get("/{slug}/embed.js")
async def embed_js(slug: str, db: AsyncSession = Depends(get_db)):
    chatbot = await _get_active_chatbot(slug, db)
    js = EMBED_JS_TEMPLATE.format(
        slug=chatbot.slug,
        name=chatbot.name.replace('"', '\\"'),
        brand_color=chatbot.brand_color,
        welcome_message=chatbot.welcome_message.replace('"', '\\"').replace("\n", "\\n"),
    )
    return Response(content=js, media_type="application/javascript")


@router.get("/{slug}/config.json")
async def widget_config(slug: str, db: AsyncSession = Depends(get_db)):
    chatbot = await _get_active_chatbot(slug, db)
    return {
        "slug": chatbot.slug,
        "name": chatbot.name,
        "brand_color": chatbot.brand_color,
        "welcome_message": chatbot.welcome_message,
    }
