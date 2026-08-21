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

Deliberately out of scope for this first cut (tracked as follow-ups, not silently
dropped): DHIS2 (its chat route requires a connection_id with no natural home in an
OpenAI-shaped request) and HivaTrace (needs a specific claim_id, not a natural-language
question — doesn't fit the chat paradigm at all).
"""

import logging

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from app.backends import hiva_assistant, hivalink
from app.schemas import ChatCompletionRequest, ChatCompletionResponse, ModelCard, ModelList

logger = logging.getLogger("hiva.librechat_adapter")

app = FastAPI(title="HIVA LibreChat Adapter")

MODELS = ["hivalink"]  # "hiva-assistant:<slug>" model ids are dynamic, not listed here


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/models", response_model=ModelList)
async def list_models():
    return ModelList(data=[ModelCard(id=m) for m in MODELS])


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

    if req.model == "hivalink":
        api_key = authorization.removeprefix("Bearer ").strip()
        if not api_key:
            raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <HIVA API key>")
        answer = await hivalink.query(api_key=api_key, question=question, session_id=session_id)
    elif req.model.startswith("hiva-assistant:"):
        slug = req.model.split(":", 1)[1]
        if not slug:
            raise HTTPException(status_code=400, detail="Missing chatbot slug in model id")
        answer = await hiva_assistant.query(slug=slug, question=question, session_id=session_id)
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
