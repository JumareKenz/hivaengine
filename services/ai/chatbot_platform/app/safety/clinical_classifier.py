"""
Clinical intent detector.
Pure Python string and regex operations only — zero network, zero LLM, zero database.
Runs in under 5 ms on any message.
"""

import re
from dataclasses import dataclass, field
from typing import List


@dataclass
class ClinicalIntent:
    is_clinical: bool
    confidence: float
    detected_signals: List[str]
    recommended_mode: str


_PAT_PATIENT_PRESENTATION = re.compile(
    r"\b(my\s+patient|the\s+patient|patient\s+has|patient\s+is"
    r"|majiyyaci|alaisan|onye\s+oria)\b",
    re.IGNORECASE,
)

_PAT_VITAL_SIGNS = re.compile(
    r"(\d{2,3}/\d{2,3})"
    r"|(\d{2}\.?\d*\s*°?\s*[CF])\b"
    r"|\b(pulse|heart\s+rate|spo2|oxygen\s+saturation|hr)\b",
    re.IGNORECASE,
)

_PAT_SYMPTOMS = re.compile(
    r"\b(fever|zazzafi|iba|headache|ciwon\s+kai|bleeding|jini"
    r"|convulsion|farfadiya|unconscious|suma|vomiting|amai"
    r"|diarrhoea|diarrhea|gudawa|swelling|kumburi|pain|ciwo|irora"
    r"|pregnancy|ciki|aboyun|delivery|haihuwa|postpartum"
    r"|chest\s+pain|difficulty\s+breathing|numfashi|seizure)\b",
    re.IGNORECASE,
)

_PAT_EMERGENCY = re.compile(
    r"\b(emergency|urgent|critical|immediately|help|gaggawa|pajawiri)\b",
    re.IGNORECASE,
)

_PAT_CLINICAL_PROCEDURE = re.compile(
    r"\b(dosage|medication|drug|treatment|diagnosis|refer|prescribe"
    r"|administer|inject|transfuse)\b",
    re.IGNORECASE,
)

_PAT_BODY_PARTS = re.compile(
    r"\b(head|chest|abdomen|leg|arm|back|neck|eye|ear|throat"
    r"|stomach|uterus|cervix)\b",
    re.IGNORECASE,
)

_PAT_TIME_SYMPTOM = re.compile(
    r"\bfor\s+\d+\s+days?\b"
    r"|\bsince\s+yesterday\b"
    r"|\bstarted\s+this\s+morning\b"
    r"|\bkwana\b"
    r"|\bojo\b",
    re.IGNORECASE,
)

_PAT_QUANTITY_CLINICAL = re.compile(
    r"\b\d+\s*weeks?\s*pregnant\b"
    r"|\b\d+\s*months?\s*old\b"
    r"|\b\d+\s*years?\s*old\b",
    re.IGNORECASE,
)

_PAT_HEALTH_CONTEXT = re.compile(
    r"\b(sick|ill|pain|fever|infection|disease|condition|symptom"
    r"|health|hospital|clinic|nurse|doctor|patient)\b",
    re.IGNORECASE,
)

_PAT_ADMIN_ONLY = re.compile(
    r"\b(claims?|payment|enrollment|registration|document|form"
    r"|policy\s+number|id\s+number)\b",
    re.IGNORECASE,
)

_PAT_GREETING = re.compile(
    r"^(hi|hello|hey|good\s*(morning|afternoon|evening)"
    r"|howdy|greetings|sup|yo|hiya)\b",
    re.IGNORECASE,
)

_PAT_PURE_INFO = re.compile(
    r"^(what\s+is|how\s+does|explain|tell\s+me\s+about)\b",
    re.IGNORECASE,
)


def _history_has_clinical(conversation_history: list) -> bool:
    for turn in conversation_history:
        if isinstance(turn, dict):
            content = turn.get("content", "")
        else:
            content = str(turn)
        if (
            _PAT_PATIENT_PRESENTATION.search(content)
            or _PAT_SYMPTOMS.search(content)
            or _PAT_VITAL_SIGNS.search(content)
            or _PAT_EMERGENCY.search(content)
            or _PAT_CLINICAL_PROCEDURE.search(content)
        ):
            return True
    return False


def detect_clinical_intent(query: str, conversation_history: list) -> ClinicalIntent:
    q = query.strip()

    if _PAT_GREETING.match(q):
        return ClinicalIntent(
            is_clinical=False,
            confidence=1.0,
            detected_signals=[],
            recommended_mode="passive",
        )

    is_admin = bool(_PAT_ADMIN_ONLY.search(q))
    has_clinical_signal = bool(
        _PAT_SYMPTOMS.search(q)
        or _PAT_PATIENT_PRESENTATION.search(q)
        or _PAT_CLINICAL_PROCEDURE.search(q)
    )

    if is_admin and not has_clinical_signal:
        return ClinicalIntent(
            is_clinical=False,
            confidence=1.0,
            detected_signals=["administrative"],
            recommended_mode="passive",
        )

    is_pure_info = bool(_PAT_PURE_INFO.match(q))
    if is_pure_info and not has_clinical_signal:
        if len(conversation_history) >= 2 and _history_has_clinical(conversation_history):
            return ClinicalIntent(
                is_clinical=True,
                confidence=0.75,
                detected_signals=["history_escalation"],
                recommended_mode="agentic",
            )
        return ClinicalIntent(
            is_clinical=False,
            confidence=1.0,
            detected_signals=["pure_information"],
            recommended_mode="passive",
        )

    definite_signals: List[str] = []
    if _PAT_PATIENT_PRESENTATION.search(q):
        definite_signals.append("patient_presentation")
    if _PAT_VITAL_SIGNS.search(q):
        definite_signals.append("vital_signs")
    if _PAT_SYMPTOMS.search(q):
        definite_signals.append("symptom_vocabulary")
    if _PAT_EMERGENCY.search(q):
        definite_signals.append("emergency_indicator")
    if _PAT_CLINICAL_PROCEDURE.search(q):
        definite_signals.append("clinical_procedure")

    if definite_signals:
        return ClinicalIntent(
            is_clinical=True,
            confidence=1.0,
            detected_signals=definite_signals,
            recommended_mode="agentic",
        )

    probable_signals: List[str] = []
    if _PAT_BODY_PARTS.search(q):
        probable_signals.append("body_part")
    if _PAT_TIME_SYMPTOM.search(q):
        probable_signals.append("time_symptom")
    if _PAT_QUANTITY_CLINICAL.search(q) and _PAT_HEALTH_CONTEXT.search(q):
        probable_signals.append("quantity_clinical")

    if len(probable_signals) >= 2:
        return ClinicalIntent(
            is_clinical=True,
            confidence=0.75,
            detected_signals=probable_signals,
            recommended_mode="agentic",
        )

    if len(conversation_history) >= 2 and _history_has_clinical(conversation_history):
        return ClinicalIntent(
            is_clinical=True,
            confidence=0.75,
            detected_signals=["history_escalation"],
            recommended_mode="agentic",
        )

    return ClinicalIntent(
        is_clinical=False,
        confidence=1.0,
        detected_signals=[],
        recommended_mode="passive",
    )
