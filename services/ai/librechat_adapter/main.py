"""HIVA <-> LibreChat adapter.

LibreChat's `librechat.yaml` custom-endpoints feature only speaks the OpenAI
chat-completions protocol (POST /v1/chat/completions, GET /v1/models — see
endpoints.custom[] in LibreChat's docs). None of HIVA's actual product APIs speak that
protocol natively (each has its own request/response shape — UniversalQueryRequest,
Dhis2ChatQueryIn, ChatRequest, ...), so this service sits between LibreChat and those
real APIs, translating one call into the other per selected "model" (= HIVA product).

Auth is pass-through, not owned here: the caller's HIVA API key travels in the OpenAI
`Authorization: Bearer <key>` header exactly as LibreChat sends it (LibreChat stores it
as the user-supplied apiKey for the custom endpoint), and this service forwards it as
each backend's own X-API-Key header. Existing scoped-key auth and HIU metering on the
target service therefore apply completely unchanged — this adapter never authenticates
on its own behalf and holds no credentials of its own.

DHIS2's connection-selection problem (its chat route requires a connection_id with no
natural home in an OpenAI-shaped request) is solved below without any LibreChat source
change: list_models() lists the caller's actual DHIS2 connections as synthetic per-org model
ids (see app/backends/dhis2.py's docstring for why this works — LibreChat's `models.fetch:
true` already calls GET /v1/models with the user's own API key as Bearer auth). Still out of
scope for this first cut: HivaTrace, which needs a specific claim_id rather than a
natural-language question and doesn't fit the chat paradigm at all.
"""

import json
import logging
import time
import uuid
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from app.backends import dhis2, hiva_ask, hiva_assistant, hivalink
from app.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    CreateAssistantRequest,
    CreateAssistantResponse,
    ModelCard,
    ModelList,
)
from app.setup.router import router as setup_router

logger = logging.getLogger("hiva.librechat_adapter")

app = FastAPI(title="HIVA LibreChat Adapter")
app.include_router(setup_router)

STATIC_MODELS = ["hiva-ask", "hivalink"]  # "hiva-assistant:<slug>" and "dhis2:<id>:<slug>" are dynamic


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/models", response_model=ModelList)
async def list_models(authorization: str = Header(default="")):
    models = list(STATIC_MODELS)
    api_key = authorization.removeprefix("Bearer ").strip()
    if api_key:
        # Best-effort: an org with no DHIS2 connections/Hiva Assistants (or a key not scoped
        # for that surface) just sees no entries, same as if the endpoint weren't configured.
        try:
            models.extend(await dhis2.list_connection_models(api_key=api_key))
        except Exception:
            logger.warning("Failed to list DHIS2 connections for model listing", exc_info=True)
        try:
            models.extend(await hiva_assistant.list_org_chatbots(api_key=api_key))
        except Exception:
            logger.warning("Failed to list Hiva Assistants for model listing", exc_info=True)
    return ModelList(data=[ModelCard(id=m) for m in models])


def _last_user_message(req: ChatCompletionRequest) -> str:
    for msg in reversed(req.messages):
        if msg.role == "user":
            return msg.content
    raise HTTPException(status_code=400, detail="No user message in request")


async def _sse_stream(model: str, answer: str) -> AsyncIterator[str]:
    """LibreChat's agent framework (packages/api/src/endpoints/openai/config.ts) defaults
    every custom-endpoint client to `streaming: true`, so it always sends `stream: true` and
    expects an OpenAI-compatible SSE response here — never a plain JSON body, even though
    none of our backends produce real token-by-token output. Without this, LibreChat's stream
    reader gets a `Content-Type: application/json` body where it expects `text/event-stream`
    and silently renders an empty assistant message (no error, no console log) instead of the
    real, already-computed answer. One "delta" chunk carrying the full answer satisfies the
    protocol; it just arrives all at once rather than word-by-word."""
    chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())
    base = {"id": chunk_id, "object": "chat.completion.chunk", "created": created, "model": model}
    content_chunk = {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": answer}, "finish_reason": None}]}
    stop_chunk = {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    yield f"data: {json.dumps(content_chunk)}\n\n"
    yield f"data: {json.dumps(stop_chunk)}\n\n"
    yield "data: [DONE]\n\n"


@app.post("/v1/chat/completions")
async def chat_completions(
    req: ChatCompletionRequest,
    authorization: str = Header(default=""),
):
    question = _last_user_message(req)
    session_id = req.user or "librechat-default"

    api_key = authorization.removeprefix("Bearer ").strip()

    if req.model == "hiva-ask":
        # The only backend that's a genuine multi-turn conversation with an LLM (not a
        # single-question product API call) — needs the full message history, not just the
        # last question _last_user_message extracts for every other model.
        answer = await hiva_ask.query(messages=[m.model_dump() for m in req.messages])
    elif req.model == "hivalink":
        if not api_key:
            raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <HIVA API key>")
        answer = await hivalink.query(api_key=api_key, question=question, session_id=session_id)
    elif req.model.startswith("hiva-assistant:"):
        try:
            slug = hiva_assistant.parse_slug(req.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        answer = await hiva_assistant.query(slug=slug, question=question, session_id=session_id)
    elif req.model.startswith("dhis2:"):
        if not api_key:
            raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <HIVA API key>")
        try:
            connection_id = dhis2.parse_connection_id(req.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        answer = await dhis2.query(api_key=api_key, connection_id=connection_id, question=question, session_id=session_id)
    else:
        raise HTTPException(status_code=404, detail=f"Unknown model '{req.model}'")

    if req.stream:
        return StreamingResponse(_sse_stream(req.model, answer), media_type="text/event-stream")
    return ChatCompletionResponse.from_answer(req.model, answer)


@app.post("/v1/hiva-assistants", response_model=CreateAssistantResponse)
async def create_hiva_assistant(
    body: CreateAssistantRequest,
    authorization: str = Header(default=""),
):
    """Called by LibreChat's own backend (api/server/routes/hiva.js in the vendored fork),
    not directly by the browser — that route resolves the calling user's stored "Hiva
    Assistant" endpoint API key server-side and forwards it here as Authorization: Bearer."""
    api_key = authorization.removeprefix("Bearer ").strip()
    if not api_key:
        raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <HIVA API key>")
    try:
        result = await hiva_assistant.create_and_activate(
            api_key=api_key, name=body.name, instructions=body.instructions,
        )
    except hiva_assistant.HivaPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except hiva_assistant.HivaInsufficientBalanceError as exc:
        raise HTTPException(status_code=402, detail=str(exc))
    except hiva_assistant.HivaQuotaExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="chatbot_platform is temporarily unavailable. Please try again shortly.")
    return CreateAssistantResponse(**result)


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc: HTTPException):
    # OpenAI-shaped error body — some OpenAI-compatible clients (LibreChat included) expect
    # errors nested under an "error" key rather than FastAPI's default {"detail": ...}.
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"message": exc.detail, "type": "hiva_adapter_error"}},
    )
