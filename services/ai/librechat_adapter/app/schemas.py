"""OpenAI chat-completions-compatible request/response shapes — the protocol LibreChat's
custom-endpoints feature speaks. See librechat.yaml's endpoints.custom[] config."""

import time
import uuid
from typing import List, Literal, Optional

from pydantic import BaseModel


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[ChatMessage]
    stream: bool = False
    # LibreChat conversation id — reused as our downstream session/conversation key so a
    # multi-turn LibreChat conversation maps onto one HIVA conversation, not a fresh one per turn.
    user: Optional[str] = None


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatMessage
    finish_reason: str = "stop"


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: List[ChatCompletionChoice]

    @classmethod
    def from_answer(cls, model: str, answer: str) -> "ChatCompletionResponse":
        return cls(
            id=f"chatcmpl-{uuid.uuid4().hex}",
            created=int(time.time()),
            model=model,
            choices=[ChatCompletionChoice(message=ChatMessage(role="assistant", content=answer))],
        )


class ModelCard(BaseModel):
    id: str
    object: str = "model"
    created: int = 0
    owned_by: str = "hiva"


class ModelList(BaseModel):
    object: str = "list"
    data: List[ModelCard]


class CreateAssistantRequest(BaseModel):
    name: str
    instructions: Optional[str] = None


class CreateAssistantResponse(BaseModel):
    slug: str
    name: str
    model: str
