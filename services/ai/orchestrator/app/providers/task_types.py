"""Split out from model_router.py so importing the TaskType enum doesn't force-load shared.llm
(and all of its provider-SDK dependencies) into modules that only need the type, not a client."""

from enum import Enum


class TaskType(str, Enum):
    REASONING = "reasoning"
    CODING = "coding"
    VISION = "vision"
    SPEECH = "speech"
    EXTRACTION = "extraction"
    EMBEDDING = "embedding"
