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

import logging

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from app.backends import dhis2, hiva_assistant, hivalink
from app.schemas import ChatCompletionRequest, ChatCompletionResponse, ModelCard, ModelList

logger = logging.getLogger("hiva.librechat_adapter")

app = FastAPI(title="HIVA LibreChat Adapter")

STATIC_MODELS = ["hivalink"]  # "hiva-assistant:<slug>" and "dhis2:<id>:<slug>" are dynamic


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/models", response_model=ModelList)
async def list_models(authorization: str = Header(default="")):
    models = list(STATIC_MODELS)
    api_key = authorization.removeprefix("Bearer ").strip()
    if api_key:
        # Best-effort: an org with no DHIS2 connections (or a key not scoped for dhis2) just
        # sees no dhis2:* entries, same as if this endpoint weren't configured at all.
        try:
            models.extend(await dhis2.list_connection_models(api_key=api_key))
        except Exception:
            logger.warning("Failed to list DHIS2 connections for model listing", exc_info=True)
    return ModelList(data=[ModelCard(id=m) for m in models])


def _last_user_message(req: ChatCompletionRequest) -> str:
    for msg in reversed(req.messages):
        if msg.role == "user":
            return msg.content
    raise HTTPException(status_code=400, detail="No user message in request")


@app.post("/v1/chat/completions", response_model=ChatCompletionResponse)
async def chat_completions(
    req: ChatCompletionRequest,
    authorization: str = Header(default=""),
):
    question = _last_user_message(req)
    session_id = req.user or "librechat-default"

    api_key = authorization.removeprefix("Bearer ").strip()

    if req.model == "hivalink":
        if not api_key:
            raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <HIVA API key>")
        answer = await hivalink.query(api_key=api_key, question=question, session_id=session_id)
    elif req.model.startswith("hiva-assistant:"):
        slug = req.model.split(":", 1)[1]
        if not slug:
            raise HTTPException(status_code=400, detail="Missing chatbot slug in model id")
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

    return ChatCompletionResponse.from_answer(req.model, answer)


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc: HTTPException):
    # OpenAI-shaped error body — some OpenAI-compatible clients (LibreChat included) expect
    # errors nested under an "error" key rather than FastAPI's default {"detail": ...}.
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"message": exc.detail, "type": "hiva_adapter_error"}},
    )
