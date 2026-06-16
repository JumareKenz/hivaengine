"""
Agentic conversation engine — Layer 2.

Wraps the existing query_chatbot / hybrid_retrieve pipeline with a six-phase
clinical reasoning FSM. Activated when clinical intent is detected or when
chatbot.agent_mode == 'force_agentic'.

Session state lives in Redis DB 3.  All DB writes use the existing
conversation_manager; agent-specific columns are written via raw SQL with a
try/except guard (migration 004 may not yet have run).

Log fields always present: session_id, chatbot_id, phase, turn_count, mode,
is_clinical, processing_time_ms.  User message content, patient data, audio,
and phone numbers are never logged.
"""

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chatbot import Chatbot

logger = logging.getLogger(__name__)

_ENGINE_VERSION = "1.0.0"

AGENT_SESSION_TTL = 7200
AGENT_SESSION_EXPIRY_SECONDS = 7200
PHASE_HISTORY_LIMITS = {
    "INTAKE": 4,
    "ASSESS": 6,
    "CLARIFY": 6,
    "DANGER_CHECK": 999,
    "DIAGNOSE": 8,
    "TREAT": 8,
}

_PHASE_INSTRUCTION = {
    "INTAKE": (
        "Gather structured patient information. Ask for what is missing, one thing at a time. "
        "Do not speculate yet. You need: chief complaint, age, and at least one symptom to proceed."
    ),
    "ASSESS": (
        "Analyse the patient data collected. Form a differential diagnosis. State your working "
        "diagnosis and confidence (0-100). Identify what single piece of information would most "
        "change your assessment. Set ready_to_advance=true when you have a working assessment."
    ),
    "CLARIFY": (
        "Ask ONE targeted question that would most increase diagnostic confidence. Do not ask "
        "multiple questions. Do not speculate beyond the data collected so far. "
        "Set ready_to_advance=true if confidence reaches 70 or after 3 clarifying questions."
    ),
    "DANGER_CHECK": (
        "Evaluate the full patient picture for ALL of the following danger signs and report every "
        "one that applies: (1) convulsions or history of convulsions, (2) loss of consciousness, "
        "(3) active severe bleeding, (4) respiratory distress or SpO2 < 94%, "
        "(5) BP >= 160/110 in pregnancy or postpartum, (6) signs of shock (rapid weak pulse, "
        "cold clammy skin), (7) severe abdominal pain in pregnancy. "
        "Use the knowledge base — thresholds come from loaded documents. "
        "Always set ready_to_advance=true after this check."
    ),
    "DIAGNOSE": (
        "State the working diagnosis clearly. Cite the specific document and section from the "
        "knowledge base that supports it. State your confidence. Use 'consistent with' — never "
        "'the diagnosis is'. If danger signs were found in this encounter, lead with a referral "
        "recommendation BEFORE any other guidance. Set ready_to_advance=true."
    ),
    "TREAT": (
        "Provide step-by-step management protocol from the knowledge base. Ask if a specific drug "
        "is available before giving any dosage. Adapt guidance to what is available. "
        "At the end of the encounter generate a handover note summarising: patient demographics, "
        "chief complaint, key findings, working diagnosis, interventions given, and next steps."
    ),
}

_STRUCTURED_OUTPUT_CONTRACT = """\
Respond ONLY with valid JSON matching exactly this schema — no text before or after, no markdown, no code fences:
{
  "message": "string",
  "phase": "string",
  "working_diagnosis": "string or null",
  "confidence": "integer 0-100",
  "danger_signs": ["array of strings"],
  "protocol_cited": "string or null",
  "document_section": "string or null",
  "clarifying_question": "string or null",
  "ready_to_advance": "boolean",
  "handover_note": "string or null"
}"""

_IDENTITY_CONSTRAINT = """\
You are a clinical decision support agent. You support human clinical decisions — you never replace them.
You reason exclusively from the knowledge base context provided to you.
You never hallucinate clinical guidance not present in that context.
Always cite the specific document and section supporting your guidance.
Say "consistent with" — never "the diagnosis is".
Never give drug dosages before confirming availability.
Respond in {language}."""

_PAT_AGE = re.compile(r"(\d+)\s*(?:years?|months?)\s*old", re.IGNORECASE)
_PAT_GENDER_F = re.compile(r"\b(female|woman|girl|she|her|pregnant)\b", re.IGNORECASE)
_PAT_GENDER_M = re.compile(r"\b(male|man|boy|he|his)\b", re.IGNORECASE)
_PAT_SYMPTOMS_EXTRACT = re.compile(
    r"\b(fever|headache|bleeding|convulsion|unconscious|vomiting|diarrhoea|diarrhea"
    r"|swelling|pain|chest\s+pain|difficulty\s+breathing|seizure|malaria|anaemia|anemia"
    r"|jaundice|oedema|edema|breathlessness|pallor)\b",
    re.IGNORECASE,
)
_PAT_BP = re.compile(r"(\d{2,3}/\d{2,3})")
_PAT_GEST = re.compile(r"(\d+)\s*weeks?\s*(?:pregnant|gestation)", re.IGNORECASE)
_PAT_CHIEF = re.compile(
    r"\b(fever|headache|bleeding|convulsion|unconscious|vomiting|diarrhoea|diarrhea"
    r"|swelling|pain|seizure|breathlessness)\b",
    re.IGNORECASE,
)

_PAT_DANGER_HIGH_BP = re.compile(
    r"(?:1[6-9]\d|[2-9]\d{2})/(?:1[1-9]\d|[2-9]\d{2})"
)
_PAT_DANGER_CONVULSION = re.compile(
    r"\b(convulsion|seizure|fitting|fits)\b", re.IGNORECASE
)
_PAT_DANGER_UNCONSCIOUS = re.compile(
    r"\b(unconscious|unresponsive|not\s+responding|collapsed)\b", re.IGNORECASE
)
_PAT_DANGER_BLEEDING = re.compile(
    r"\b(severe\s+bleeding|heavy\s+bleeding|haemorrhage|hemorrhage|soaking)\b",
    re.IGNORECASE,
)

_PAT_NEW_PATIENT = re.compile(
    r"^(new\s+patient|start\s+over|sabon\s+majiyyaci|alaisan\s+titun|patient\s+ohun)\s*[.!?]?$",
    re.IGNORECASE,
)
_PAT_END_SESSION = re.compile(
    r"^(end\s+session|done|finished|mun\s+gama|a\s+par[ií]|o\s+zuru)\s*[.!?]?$",
    re.IGNORECASE,
)

_HAUSA_MARKERS = {"da", "na", "ya", "shi", "ita", "su", "mai", "ba", "ne", "ce",
                   "zazzafi", "ciki", "haihuwa"}
_YORUBA_MARKERS = {"ti", "ni", "si", "fun", "lati", "ati", "bi", "nitori", "iba", "alaisan"}
_IGBO_MARKERS = {"ha", "ndi", "oge", "ihe", "onye", "oria"}
_PIDGIN_MARKERS = {"don", "dey", "make", "wetin", "abi"}
_PIDGIN_PHRASES = re.compile(r"\b(na\s+im|no\s+be)\b", re.IGNORECASE)


@dataclass
class AgentResponse:
    message: str
    phase: str
    confidence: int
    danger_signs: List[str]
    protocol_cited: Optional[str]
    document_section: Optional[str]
    working_diagnosis: Optional[str]
    handover_note: Optional[str]
    session_id: str
    turn_count: int
    mode: str
    is_clinical: bool
    degraded: bool = False
    degraded_reason: Optional[str] = None


def _empty_patient_data() -> dict:
    return {
        "age": None,
        "gender": None,
        "symptoms": [],
        "vitals": {},
        "gestation_weeks": None,
        "chief_complaint": None,
    }


def _new_session(session_id: str, chatbot_id: str, user_identifier: str,
                 knowledge_base_id: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "session_id": session_id,
        "chatbot_id": chatbot_id,
        "user_identifier": user_identifier,
        "phase": "INTAKE",
        "language": "English",
        "mode": "undetermined",
        "patient_data": _empty_patient_data(),
        "differential": [],
        "clarifying_qs_asked": 0,
        "danger_signs_found": [],
        "diagnosis_confidence": 0,
        "protocol_cited": None,
        "knowledge_base_id": knowledge_base_id,
        "drug_availability_checked": False,
        "turn_count": 0,
        "clinical_intent_score": 0.0,
        "llm_json_failure_count": 0,
        "referral_recommended": False,
        "started_at": now,
        "last_active_at": now,
        "danger_check_done": False,
        "diagnose_done": False,
    }


async def _load_session(redis, session_id: str, chatbot_id: str) -> Optional[dict]:
    key = f"agent:session:{chatbot_id}:{session_id}"
    try:
        raw = await redis.get(key)
    except Exception as exc:
        logger.warning("redis_load_failure session_id=%s error=%s", session_id, exc)
        return None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


async def _save_session(redis, session: dict) -> None:
    key = f"agent:session:{session['chatbot_id']}:{session['session_id']}"
    try:
        await redis.setex(key, AGENT_SESSION_TTL, json.dumps(session))
    except Exception as exc:
        logger.error(
            "redis_session_write_failure session_id=%s chatbot_id=%s error=%s",
            session.get("session_id"), session.get("chatbot_id"), exc,
        )


async def _delete_session(redis, chatbot_id: str, session_id: str) -> None:
    key = f"agent:session:{chatbot_id}:{session_id}"
    await redis.delete(key)


def _detect_language(text: str) -> str:
    words = set(re.findall(r"\w+", text.lower()))
    if words & _HAUSA_MARKERS:
        return "Hausa"
    if words & _YORUBA_MARKERS:
        return "Yoruba"
    if words & _IGBO_MARKERS:
        return "Igbo"
    if (words & _PIDGIN_MARKERS) or _PIDGIN_PHRASES.search(text):
        return "Nigerian Pidgin"
    return "English"


def _extract_patient_data(message: str, patient_data: dict) -> dict:
    age_m = _PAT_AGE.search(message)
    if age_m and not patient_data.get("age"):
        patient_data["age"] = age_m.group(0)

    if not patient_data.get("gender"):
        if _PAT_GENDER_F.search(message):
            patient_data["gender"] = "female"
        elif _PAT_GENDER_M.search(message):
            patient_data["gender"] = "male"

    found_symptoms = [m.lower() for m in _PAT_SYMPTOMS_EXTRACT.findall(message)]
    existing = [s.lower() for s in patient_data.get("symptoms", [])]
    for s in found_symptoms:
        if s not in existing:
            patient_data.setdefault("symptoms", []).append(s)
            existing.append(s)

    if not patient_data.get("chief_complaint"):
        chief_m = _PAT_CHIEF.search(message)
        if chief_m:
            patient_data["chief_complaint"] = chief_m.group(0).lower()
        elif found_symptoms:
            patient_data["chief_complaint"] = found_symptoms[0]

    bp_m = _PAT_BP.search(message)
    if bp_m:
        patient_data.setdefault("vitals", {})["bp"] = bp_m.group(1)

    gest_m = _PAT_GEST.search(message)
    if gest_m and not patient_data.get("gestation_weeks"):
        try:
            patient_data["gestation_weeks"] = int(gest_m.group(1))
        except ValueError:
            pass

    return patient_data


def _intake_exit_met(patient_data: dict) -> bool:
    has_complaint = bool(patient_data.get("chief_complaint"))
    has_age = bool(patient_data.get("age"))
    has_2_symptoms = len(patient_data.get("symptoms", [])) >= 2
    return has_complaint and (has_age or has_2_symptoms)


def _resolve_phase_for_turn(session: dict) -> str:
    phase = session.get("phase", "INTAKE")

    if phase == "INTAKE" and _intake_exit_met(session.get("patient_data", {})):
        return "ASSESS"

    if phase == "CLARIFY":
        qs = session.get("clarifying_qs_asked", 0)
        conf = session.get("diagnosis_confidence", 0)
        if qs >= 3 or conf >= 70:
            return "DANGER_CHECK"

    if phase == "DANGER_CHECK" and session.get("danger_check_done"):
        return "DIAGNOSE"

    if phase == "DIAGNOSE" and session.get("diagnose_done"):
        return "TREAT"

    return phase


def _scan_local_danger_signs(text: str) -> List[str]:
    signs: List[str] = []
    if _PAT_DANGER_HIGH_BP.search(text):
        signs.append("BP \u2265 160/110 detected")
    if _PAT_DANGER_CONVULSION.search(text):
        signs.append("Convulsion/seizure language detected")
    if _PAT_DANGER_UNCONSCIOUS.search(text):
        signs.append("Unconscious/unresponsive language detected")
    if _PAT_DANGER_BLEEDING.search(text):
        signs.append("Severe bleeding language detected")
    return signs


def build_agent_prompt(session: dict, phase: str, knowledge_base_context: str, channel: str = "web") -> List[dict]:
    language = session.get("language", "English")
    identity = _IDENTITY_CONSTRAINT.format(language=language)
    phase_instruction = _PHASE_INSTRUCTION.get(phase, _PHASE_INSTRUCTION["INTAKE"])

    system_content = f"{identity}\n\n{phase_instruction}\n\n{_STRUCTURED_OUTPUT_CONTRACT}"

    if channel == "voice":
        system_content += (
            "\n\nThe user is on a voice channel. Keep the \"message\" field to max 3 sentences. "
            "No lists, no markdown, no headers. One key point only."
        )

    messages: List[dict] = [{"role": "system", "content": system_content}]

    limit = PHASE_HISTORY_LIMITS.get(phase, 6)
    history_key = f"_conversation_history"
    history = session.get(history_key, [])
    for turn in history[-limit:]:
        messages.append(turn)

    patient_json = json.dumps(session.get("patient_data", {}), indent=2)
    messages.append({
        "role": "system",
        "content": f"Current patient data:\n{patient_json}",
    })

    if knowledge_base_context:
        messages.append({
            "role": "system",
            "content": f"Relevant knowledge base content:\n{knowledge_base_context}",
        })

    return messages


def _parse_llm_json(raw: str) -> Optional[dict]:
    raw = raw.strip()
    fence_m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fence_m:
        raw = fence_m.group(1)
    brace_m = re.search(r"\{.*\}", raw, re.DOTALL)
    if brace_m:
        raw = brace_m.group(0)
    try:
        return json.loads(raw)
    except Exception:
        return None


async def process_agent_turn(
    session_id: str,
    chatbot_id: str,
    user_message: str,
    chatbot: Chatbot,
    db: AsyncSession,
    redis,
    conversation_id=None,
    channel: str = "web",
) -> AgentResponse:
    from app.services.rag_engine import hybrid_retrieve, query_chatbot
    from app.services.llm_client import call_llm
    from app.safety.clinical_classifier import detect_clinical_intent

    t_start = datetime.now(timezone.utc)

    session = await _load_session(redis, session_id, chatbot_id)

    if session is not None:
        last_active_str = session.get("last_active_at", "")
        try:
            last_active = datetime.fromisoformat(last_active_str)
            if last_active.tzinfo is None:
                last_active = last_active.replace(tzinfo=timezone.utc)
            age_s = (datetime.now(timezone.utc) - last_active).total_seconds()
            if age_s > AGENT_SESSION_EXPIRY_SECONDS:
                await _delete_session(redis, chatbot_id, session_id)
                session = None
                expired_notice = "Your previous session has expired. Starting a new encounter."
            else:
                expired_notice = None
        except Exception:
            expired_notice = None
    else:
        expired_notice = None

    if session is None:
        session = _new_session(session_id, chatbot_id, "", str(chatbot.id))
        logger.info(
            "session_created session_id=%s chatbot_id=%s phase=%s turn_count=%d mode=%s is_clinical=%s processing_time_ms=0",
            session_id, chatbot_id, session["phase"], 0, session["mode"], False,
        )

    turn_count = session.get("turn_count", 0)

    if session.get("_conversation_history") is None:
        session["_conversation_history"] = []
    session["_conversation_history"].append({"role": "user", "content": user_message})

    if turn_count == 0:
        lang = _detect_language(user_message)
        session["language"] = lang

    clean_msg = re.sub(r"[^\w\s]", "", user_message.strip()).lower()

    if _PAT_NEW_PATIENT.match(clean_msg) or _PAT_NEW_PATIENT.match(user_message.strip()):
        await _delete_session(redis, chatbot_id, session_id)
        fresh = _new_session(session_id, chatbot_id, "", str(chatbot.id))
        lang = _detect_language(user_message)
        fresh["language"] = lang
        await _save_session(redis, fresh)
        opening = (
            "New patient encounter started. Please tell me about your patient: "
            "what is the main complaint, and how old is the patient?"
        )
        return AgentResponse(
            message=opening, phase="INTAKE", confidence=0, danger_signs=[],
            protocol_cited=None, document_section=None, working_diagnosis=None,
            handover_note=None, session_id=session_id, turn_count=0,
            mode="agentic", is_clinical=True,
        )

    if _PAT_END_SESSION.match(clean_msg) or _PAT_END_SESSION.match(user_message.strip()):
        handover = None
        if session.get("phase") == "TREAT":
            pd = session.get("patient_data", {})
            handover = (
                f"Handover note — {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n"
                f"Patient: {pd.get('age', 'unknown age')}, {pd.get('gender', 'unknown gender')}\n"
                f"Chief complaint: {pd.get('chief_complaint', 'not recorded')}\n"
                f"Working diagnosis: {session.get('differential', [{}])[0].get('condition', 'pending') if session.get('differential') else 'pending'}\n"
                f"Danger signs: {', '.join(session.get('danger_signs_found', [])) or 'none'}\n"
                f"Session closed by clinician."
            )
        await _delete_session(redis, chatbot_id, session_id)
        closing = "Encounter closed. " + (handover or "Thank you.")
        return AgentResponse(
            message=closing, phase="TREAT", confidence=session.get("diagnosis_confidence", 0),
            danger_signs=session.get("danger_signs_found", []),
            protocol_cited=None, document_section=None,
            working_diagnosis=None, handover_note=handover,
            session_id=session_id, turn_count=turn_count,
            mode=session.get("mode", "agentic"), is_clinical=True,
        )

    try:
        agent_mode_cfg = chatbot.agent_mode
    except AttributeError:
        agent_mode_cfg = "auto"

    if agent_mode_cfg == "force_passive":
        session["mode"] = "passive"
    elif agent_mode_cfg == "force_agentic":
        session["mode"] = "agentic"
    else:
        if turn_count <= 1 or session.get("mode") == "undetermined":
            history_for_classify = [
                t for t in session.get("_conversation_history", [])
                if t.get("role") == "user"
            ]
            intent = detect_clinical_intent(user_message, history_for_classify[:-1])
            session["clinical_intent_score"] = intent.confidence
            if intent.is_clinical:
                session["mode"] = "agentic"
            else:
                session["mode"] = "passive"
            logger.info(
                "mode_determined session_id=%s chatbot_id=%s phase=%s turn_count=%d "
                "mode=%s is_clinical=%s processing_time_ms=%d",
                session_id, chatbot_id, session["phase"], turn_count,
                session["mode"], intent.is_clinical,
                int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
            )

    if session["mode"] == "passive":
        rag = await query_chatbot(db, chatbot, user_message, conversation_id=conversation_id, channel=channel)
        session["turn_count"] = turn_count + 1
        session["last_active_at"] = datetime.now(timezone.utc).isoformat()
        await _save_session(redis, session)
        return AgentResponse(
            message=rag.answer, phase="passive", confidence=int(rag.confidence_score * 100),
            danger_signs=[], protocol_cited=None, document_section=None,
            working_diagnosis=None, handover_note=None,
            session_id=session_id, turn_count=turn_count + 1,
            mode="passive", is_clinical=False,
        )

    current_phase = _resolve_phase_for_turn(session)
    if current_phase != session.get("phase"):
        prev_phase = session.get("phase")
        session["phase"] = current_phase
        logger.info(
            "phase_advanced session_id=%s chatbot_id=%s phase=%s turn_count=%d "
            "mode=%s is_clinical=%s processing_time_ms=%d from=%s to=%s reason=exit_condition_met",
            session_id, chatbot_id, current_phase, turn_count,
            session["mode"], True,
            int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
            prev_phase, current_phase,
        )

    patient_data = _extract_patient_data(user_message, session.get("patient_data", _empty_patient_data()))
    session["patient_data"] = patient_data

    # Apply the same anaphora-aware query expansion used in the RAG path:
    # if the user's message is short or contains pronouns that reference the
    # established topic ("it", "the guide", "the scheme", etc.), use the last
    # assistant turn from the session history as the retrieval query so that
    # retrieval stays on the established topic instead of being misdirected
    # by generic keywords like "guidelines".
    from app.services.rag_engine import _ANAPHORA_RE
    _retrieval_query = user_message
    _conv_history: list = session.get("_conversation_history", [])
    _is_short_q = len(user_message.split()) <= 6
    _has_anaphora_q = bool(_ANAPHORA_RE.search(user_message))
    if (_is_short_q or _has_anaphora_q) and _conv_history:
        _last_asst_msg = next(
            (m["content"] for m in reversed(_conv_history) if m.get("role") == "assistant"),
            None,
        )
        if _last_asst_msg:
            _retrieval_query = (
                _last_asst_msg[:300]
                if _has_anaphora_q
                else f"{_last_asst_msg[:200]} {user_message}"
            )

    chunks = await hybrid_retrieve(db, chatbot, _retrieval_query, top_k=chatbot.top_k)
    context_parts = []
    for i, c in enumerate(chunks[:5], 1):
        heading = f" ({c.section_heading})" if c.section_heading else ""
        context_parts.append(f"[{i}{heading}]\n{c.content}")
    knowledge_base_context = "\n\n---\n\n".join(context_parts)

    messages = build_agent_prompt(session, current_phase, knowledge_base_context, channel=channel)

    from app.services.llm_client import call_llm

    raw_response = await call_llm(messages, temperature=0.1, max_tokens=2048)
    llm_parsed = _parse_llm_json(raw_response)

    if llm_parsed is None:
        retry_messages = messages + [
            {"role": "assistant", "content": raw_response},
            {"role": "user", "content": "Your previous response was not valid JSON. Return ONLY the JSON object, nothing else."},
        ]
        raw_response2 = await call_llm(retry_messages, temperature=0.0, max_tokens=2048)
        llm_parsed = _parse_llm_json(raw_response2)

    if llm_parsed is None:
        session["llm_json_failure_count"] = session.get("llm_json_failure_count", 0) + 1
        failure_count = session["llm_json_failure_count"]
        logger.warning(
            "llm_json_failure session_id=%s chatbot_id=%s phase=%s turn_count=%d "
            "mode=%s is_clinical=%s processing_time_ms=%d count=%d",
            session_id, chatbot_id, current_phase, turn_count,
            session["mode"], True,
            int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
            failure_count,
        )
        _degraded = False
        _degraded_reason: Optional[str] = None
        if failure_count >= 3:
            session["mode"] = "passive"
            _degraded = True
            _degraded_reason = "llm_json_failures"
            logger.warning(
                "mode_downgraded_to_passive session_id=%s chatbot_id=%s phase=%s "
                "turn_count=%d mode=%s is_clinical=%s processing_time_ms=%d",
                session_id, chatbot_id, current_phase, turn_count,
                "passive", True,
                int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
            )
        session["turn_count"] = turn_count + 1
        session["last_active_at"] = datetime.now(timezone.utc).isoformat()
        await _save_session(redis, session)
        rag_fallback = await query_chatbot(db, chatbot, user_message, channel=channel)
        return AgentResponse(
            message=rag_fallback.answer, phase=current_phase,
            confidence=int(rag_fallback.confidence_score * 100),
            danger_signs=[], protocol_cited=None, document_section=None,
            working_diagnosis=None, handover_note=None,
            session_id=session_id, turn_count=turn_count + 1,
            mode=session["mode"], is_clinical=True,
            degraded=_degraded, degraded_reason=_degraded_reason,
        )

    llm_message: str = llm_parsed.get("message", "")
    llm_confidence: int = int(llm_parsed.get("confidence", 0))
    llm_danger_signs: List[str] = llm_parsed.get("danger_signs", []) or []
    llm_protocol: Optional[str] = llm_parsed.get("protocol_cited")
    llm_doc_section: Optional[str] = llm_parsed.get("document_section")
    llm_working_dx: Optional[str] = llm_parsed.get("working_diagnosis")
    llm_handover: Optional[str] = llm_parsed.get("handover_note")
    llm_ready: bool = bool(llm_parsed.get("ready_to_advance", False))
    llm_clarifying_q: Optional[str] = llm_parsed.get("clarifying_question")

    local_danger = _scan_local_danger_signs(user_message + " " + llm_message)
    all_danger = list(dict.fromkeys(llm_danger_signs + local_danger))

    if all_danger:
        new_found = [s for s in all_danger if s not in session.get("danger_signs_found", [])]
        for s in new_found:
            session.setdefault("danger_signs_found", []).append(s)
            logger.warning(
                "danger_sign_detected session_id=%s chatbot_id=%s phase=%s "
                "turn_count=%d mode=%s is_clinical=%s processing_time_ms=%d sign=%r",
                session_id, chatbot_id, current_phase, turn_count,
                session["mode"], True,
                int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
                s,
            )
        session["referral_recommended"] = True
        danger_lines = "\n".join(
            f"\u26a0 DANGER SIGN DETECTED: {s}" for s in all_danger
        )
        llm_message = (
            f"{danger_lines}\n"
            f"REFER IMMEDIATELY. The guidance below is for management WHILE ARRANGING TRANSFER "
            f"\u2014 it does not replace urgent referral.\n\n{llm_message}"
        )

    if expired_notice:
        llm_message = expired_notice + "\n\n" + llm_message

    if llm_clarifying_q and current_phase == "CLARIFY":
        session["clarifying_qs_asked"] = session.get("clarifying_qs_asked", 0) + 1

    session["diagnosis_confidence"] = llm_confidence
    if llm_working_dx:
        session["differential"] = [
            {"condition": llm_working_dx, "confidence": llm_confidence, "signals": []}
        ]
    if llm_protocol:
        session["protocol_cited"] = llm_protocol

    if current_phase == "ASSESS" and llm_ready:
        if llm_confidence >= 70:
            session["phase"] = "DANGER_CHECK"
        else:
            session["phase"] = "CLARIFY"
        logger.info(
            "phase_advanced session_id=%s chatbot_id=%s phase=%s turn_count=%d "
            "mode=%s is_clinical=%s processing_time_ms=%d from=ASSESS to=%s reason=llm_ready",
            session_id, chatbot_id, session["phase"], turn_count,
            session["mode"], True,
            int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
            session["phase"],
        )
    elif current_phase == "DANGER_CHECK":
        session["danger_check_done"] = True
        session["phase"] = "DIAGNOSE"
        logger.info(
            "phase_advanced session_id=%s chatbot_id=%s phase=%s turn_count=%d "
            "mode=%s is_clinical=%s processing_time_ms=%d from=DANGER_CHECK to=DIAGNOSE reason=one_pass_complete",
            session_id, chatbot_id, "DIAGNOSE", turn_count,
            session["mode"], True,
            int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
        )
    elif current_phase == "DIAGNOSE":
        session["diagnose_done"] = True
        session["phase"] = "TREAT"
        logger.info(
            "phase_advanced session_id=%s chatbot_id=%s phase=%s turn_count=%d "
            "mode=%s is_clinical=%s processing_time_ms=%d from=DIAGNOSE to=TREAT reason=diagnosis_delivered",
            session_id, chatbot_id, "TREAT", turn_count,
            session["mode"], True,
            int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000),
        )
    elif current_phase == "TREAT":
        if turn_count + 1 >= 12:
            session["phase"] = "TREAT"

    session["turn_count"] = turn_count + 1
    session["last_active_at"] = datetime.now(timezone.utc).isoformat()
    session["_conversation_history"].append({"role": "assistant", "content": llm_message})

    await _save_session(redis, session)

    processing_ms = int((datetime.now(timezone.utc) - t_start).total_seconds() * 1000)
    logger.info(
        "session_id=%s chatbot_id=%s phase=%s turn_count=%d mode=%s is_clinical=%s processing_time_ms=%d",
        session_id, chatbot_id, session["phase"], session["turn_count"],
        session["mode"], True, processing_ms,
    )

    return AgentResponse(
        message=llm_message,
        phase=session["phase"],
        confidence=llm_confidence,
        danger_signs=all_danger,
        protocol_cited=llm_protocol,
        document_section=llm_doc_section,
        working_diagnosis=llm_working_dx,
        handover_note=llm_handover,
        session_id=session_id,
        turn_count=session["turn_count"],
        mode=session["mode"],
        is_clinical=True,
    )


async def cleanup_expired_sessions(redis) -> None:
    while True:
        await asyncio.sleep(1800)
        try:
            keys = await redis.keys("agent:session:*")
            cleaned = 0
            now = datetime.now(timezone.utc)
            for key in keys:
                raw = await redis.get(key)
                if not raw:
                    continue
                try:
                    s = json.loads(raw)
                    last_str = s.get("last_active_at", "2000-01-01T00:00:00+00:00")
                    last = datetime.fromisoformat(last_str)
                    if last.tzinfo is None:
                        last = last.replace(tzinfo=timezone.utc)
                    if (now - last).total_seconds() > AGENT_SESSION_EXPIRY_SECONDS:
                        await redis.delete(key)
                        cleaned += 1
                except Exception:
                    pass
            if cleaned > 0:
                logger.info("session_expired count=%d action=cleanup_task", cleaned)
        except Exception as exc:
            logger.warning("Session cleanup task error: %s", exc)
