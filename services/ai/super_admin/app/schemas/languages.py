"""Language content management schemas."""

import uuid
from datetime import datetime
from typing import Dict, List, Optional
from pydantic import BaseModel

SUPPORTED_LANGUAGES = {
    "en": "English",
    "ha": "Hausa",
    "yo": "Yoruba",
    "ig": "Igbo",
    "pcm": "Nigerian Pidgin",
}


class LanguageInfo(BaseModel):
    code: str
    name: str
    string_count: int
    last_updated: Optional[datetime]


class LanguageContentItem(BaseModel):
    id: uuid.UUID
    lang_code: str
    string_key: str
    value: str
    context: Optional[str]
    updated_at: datetime

    model_config = {"from_attributes": True}


class LanguageContentUpsert(BaseModel):
    strings: Dict[str, str]


class LanguageContentResponse(BaseModel):
    lang_code: str
    items: List[LanguageContentItem]
    total: int
