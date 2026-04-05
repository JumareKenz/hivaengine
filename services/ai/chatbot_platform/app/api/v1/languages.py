"""
Language endpoints for the HIVA translation layer.

GET  /api/v1/languages/supported           — list all supported languages (no auth)
PUT  /api/v1/languages/session/{session_id} — explicitly set session language (no auth)
GET  /api/v1/languages/session/{session_id} — read current session language (no auth)
"""
from __future__ import annotations

from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/languages", tags=["languages"])

_SUPPORTED_CODES = {"ha", "yo", "ig", "pcm", "fr", "ar", "ff", "en"}
_SESSION_TTL = 3600  # seconds — must match TranslationMiddleware session_ttl


def _get_redis():
    """Lazy Redis accessor — tries both import paths (production and test)."""
    try:
        from app.core.redis_client import get_agent_redis
        return get_agent_redis()
    except ImportError:
        try:
            from chatbot_platform.app.core.redis_client import get_agent_redis
            return get_agent_redis()
        except ImportError:
            return None


@lru_cache(maxsize=1)
def _supported_languages_payload() -> dict:
    return {
        "languages": [
            {"code": "ha",  "name": "Hausa",          "native_name": "Harshen Hausa"},
            {"code": "yo",  "name": "Yoruba",          "native_name": "Èdè Yorùbá"},
            {"code": "ig",  "name": "Igbo",            "native_name": "Asụsụ Igbo"},
            {"code": "pcm", "name": "Nigerian Pidgin", "native_name": "Naijá"},
            {"code": "fr",  "name": "French",          "native_name": "Français"},
            {"code": "ar",  "name": "Arabic",          "native_name": "العربية"},
            {"code": "ff",  "name": "Fulfulde",        "native_name": "Fulfulde"},
            {"code": "en",  "name": "English",         "native_name": "English"},
        ]
    }


def _lang_info(code: str) -> dict:
    for lang in _supported_languages_payload()["languages"]:
        if lang["code"] == code:
            return lang
    return {}


# ── Request / response models ─────────────────────────────────────────────────

class SetLanguageRequest(BaseModel):
    language_code: str


class SessionLanguageResponse(BaseModel):
    session_id: str
    language_code: str
    name: str
    native_name: str


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/supported", summary="List supported translation languages")
async def get_supported_languages() -> dict:
    """
    Return all languages supported by the HIVA translation layer.

    English is included as a passthrough (no translation performed).
    This list is static and cached in memory — no database access.
    """
    return _supported_languages_payload()


@router.put(
    "/session/{session_id}",
    response_model=SessionLanguageResponse,
    summary="Set session language",
)
async def set_session_language(
    session_id: str,
    body: SetLanguageRequest,
) -> SessionLanguageResponse:
    """
    Explicitly set the language for a chat session.

    Overwrites any auto-detected language. All subsequent messages in this
    session will be translated using the chosen language — no re-detection.

    Use `language_code: "en"` to disable translation (English passthrough).

    Raises 400 if the language code is not in the supported list.
    Raises 503 if Redis is unavailable.
    """
    code = body.language_code.lower().strip()
    if code not in _SUPPORTED_CODES:
        raise HTTPException(
            status_code=400,
            detail={
                "message": f"Unsupported language code: '{code}'",
                "supported_codes": sorted(_SUPPORTED_CODES),
            },
        )

    redis = _get_redis()
    if redis is None:
        raise HTTPException(
            status_code=503,
            detail="Session store unavailable — cannot persist language preference.",
        )

    # "locked:" prefix signals to TranslationMiddleware that this is a user
    # selection — auto-detection will never override it for this session.
    stored_value = f"locked:{code}"
    key = f"session:{session_id}:language"
    await redis.set(key, stored_value, ex=_SESSION_TTL)

    # Also write to the in-process LRU cache so same-process services that
    # run without Redis (or as a fallback when Redis is temporarily down)
    # immediately see the user-selected language.
    try:
        from shared.middleware.translation import _inmem_sessions
        _inmem_sessions.set(session_id, stored_value)
    except ImportError:
        pass  # shared package not on path in this environment — Redis only

    info = _lang_info(code)
    return SessionLanguageResponse(
        session_id=session_id,
        language_code=code,
        name=info.get("name", code),
        native_name=info.get("native_name", code),
    )


@router.get(
    "/session/{session_id}",
    response_model=SessionLanguageResponse,
    summary="Get current session language",
)
async def get_session_language(session_id: str) -> SessionLanguageResponse:
    """
    Return the language currently set for a session.

    Returns `language_code: "en"` with `name: "English"` if no language
    has been set yet (session is new or expired).
    """
    redis = _get_redis()

    code = "en"
    if redis is not None:
        try:
            stored = await redis.get(f"session:{session_id}:language")
            if stored:
                # Strip "locked:" prefix written by the PUT endpoint
                raw = stored[len("locked:"):] if stored.startswith("locked:") else stored
                if raw in _SUPPORTED_CODES:
                    code = raw
        except Exception:
            pass  # Redis unavailable — default to English

    info = _lang_info(code)
    return SessionLanguageResponse(
        session_id=session_id,
        language_code=code,
        name=info.get("name", code),
        native_name=info.get("native_name", code),
    )
