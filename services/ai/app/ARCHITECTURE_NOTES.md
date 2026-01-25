# HIVA AI Architecture Notes

## Overview

This document describes the safety/grounding layers for each assistant and how to extend the system.

---

## 1. Safety & Grounding Layers by Assistant

### A. Clinical PPH Chatbot

**Entry Points:**
- `/api/v1/clinical-pph/ask` - Main query endpoint
- `/api/v1/clinical-pph/stream` - Streaming endpoint
- `/api/v1/clinical-pph/health` - Health check

**Safety Layers:**

1. **ClinicalGroundingFirewall** (`agents/clinical_grounding.py`)
   - Mandatory evidence-based responses
   - Dosage verification: All dosages must appear in source material
   - Grounding score threshold: 0.35 minimum
   - Term overlap analysis with clinical term boosting

2. **Clinical Context Tracking** (NO PII)
   - Tracks: PPH stage, bleeding severity, vital status, actions taken
   - Persists across conversation turns
   - Used to provide contextual responses

3. **Structured Output Format**
   - Assessment / Immediate Actions / Escalation / Documentation
   - Applied to clinical management queries

4. **Clinical Disclaimer**
   - Automatically appended to clinical responses
   - "This does not replace clinical judgment. Follow local protocol."

**Grounding Policy:**
- If evidence doesn't support a claim → refuse safely
- If dosage not in source → refuse
- Stricter thresholds than other assistants (MIN_EVIDENCE_SCORE=0.4, MIN_EVIDENCE_COUNT=2)

---

### B. Providers RAG Chatbot

**Entry Points:**
- `/api/v1/providers/ask` - Main query endpoint
- `/api/v1/providers/stream` - Streaming endpoint
- `/api/v1/providers/health` - Health check

**Safety Layers:**

1. **QueryClassifier** (`providers_rag/safety.py`)
   - Greeting detection
   - Off-topic detection (weather, sports, medical advice, etc.)
   - Customer query detection (redirects to state chatbot)
   - Domain relevance scoring

2. **GroundingFirewall** (`providers_rag/grounding.py`)
   - All claims must map to retrieved documents
   - Citation requirement enforced
   - Confidence scoring with thresholds

3. **SafetyGate** (`providers_rag/safety.py`)
   - Creates safe refusals
   - Validates response quality
   - Enforces citation requirements

**Domain Boundaries:**
- Provider portal operations only
- Claims submission, authorization codes, enrollee lookup
- Customer/beneficiary queries → redirected to state chatbot
- Medical advice queries → refused

---

### C. Customer/State Chatbots

**Entry Points:**
- `/api/v1/states/{state_id}/ask` - State-specific query endpoint
- `/api/v1/states/{state_id}/stream` - Streaming endpoint
- `/api/v1/states/{state_id}/health` - Health check

**Available States:** adamawa, fct, kano, zamfara, kogi, osun, rivers, sokoto, kaduna

**Safety Layers:**

1. **State Isolation** (`agents/customer_agent.py`)
   - Cross-state query detection
   - Queries about other states → refused with redirect
   - Each agent answers ONLY from its state's KB

2. **Domain Separation**
   - Provider queries → redirected to provider chatbot
   - Each state uses only its own knowledge base

3. **Config-Driven Behavior** (`state_configs/{state_id}.json`)
   - Custom greetings, refusal messages, contact info
   - Evidence thresholds per state
   - Allowed topics list
   - Custom LLM instructions

---

## 2. State Isolation Enforcement

### How It Works

1. **Query Analysis:** Before processing, `CustomerAgent._detect_cross_state_query()` scans for state name mentions
2. **Alias Matching:** Uses `STATE_ALIASES` dict to catch variations (e.g., "fct", "abuja", "federal capital")
3. **Refusal:** If another state is mentioned, returns redirect message

### Test Validation

Run the state isolation test:
```bash
cd /opt/hiva/services/ai
python -m app.state_kb.tests.state_isolation_test
```

Tests verify:
- Cross-state queries are refused
- Provider queries are redirected
- Greetings are state-specific

---

## 3. Adding a New State (End-to-End)

### Step 1: Create State Config

Create `services/ai/app/state_configs/{state_id}.json`:

```json
{
  "state_id": "newstate",
  "display_name": "New State Health Insurance",
  "greeting_message": "Hello! I'm HIVA...",
  "refusal_message": "I don't have that information.",
  "contact_info": "New State Health Insurance Agency",
  "min_evidence_score": 0.3,
  "min_evidence_count": 1,
  "allowed_topics": ["enrollment", "benefits", "eligibility", "claims"],
  "custom_instructions": "Focus on New State-specific information."
}
```

### Step 2: Add to Registry

Edit `services/ai/app/state_kb/registry.py`:

```python
kbs = {
    # ... existing states ...
    "newstate": KBDef("newstate", "New State", (state_base / "newstate",)),
}
```

### Step 3: Create Knowledge Base Documents

Create `services/ai/app/rag/faqs/branches/newstate/` directory with:
- `faqs.jsonl` - Q&A pairs
- Any additional policy documents

### Step 4: Create Router

Create `services/ai/app/api/v1/states/newstate.py`:

```python
from app.api.v1.kb_factory import build_kb_router

router = build_kb_router(kb_id="newstate", prefix="/states/newstate", tag="state:newstate")
```

### Step 5: Register Router in main.py

```python
from .api.v1.states.newstate import router as newstate_router
# ...
app.include_router(newstate_router, prefix="/api/v1")
```

### Step 6: Add to Branch Detector (Optional)

Edit `services/ai/app/services/branch_detector.py` to add branch mapping if needed.

### Step 7: Add to State Aliases (Recommended)

Edit `agents/customer_agent.py` STATE_ALIASES to add variations:

```python
STATE_ALIASES = {
    # ...
    "newstate": ["newstate", "newschema"],
}
```

---

## 4. Response Schema (Backward Compatible)

All assistants return the same base schema:

```json
{
  "answer": "string",
  "session_id": "string",
  "kb_id": "string",
  "kb_name": "string"
}
```

Extended fields (when applicable):
```json
{
  "citations": [],
  "confidence": "high|medium|low|none",
  "confidence_score": 0.0-1.0,
  "is_grounded": true|false,
  "is_refusal": true|false,
  "evidence_count": 0
}
```

---

## 5. Running Validation Tests

### Providers RAG Production Validation

```bash
cd /opt/hiva/services/ai
python -m app.providers_rag.tests.production_validation
```

### State Isolation Test

```bash
cd /opt/hiva/services/ai
python -m app.state_kb.tests.state_isolation_test
```

### Manual Endpoint Tests

```bash
# Clinical PPH
curl -X POST http://localhost:8000/api/v1/clinical-pph/ask \
  -H "Content-Type: application/json" \
  -d '{"query": "What is PPH?", "session_id": "test"}'

# State (Zamfara)
curl -X POST http://localhost:8000/api/v1/states/zamfara/ask \
  -H "Content-Type: application/json" \
  -d '{"query": "How do I enroll?", "session_id": "test"}'

# Providers
curl -X POST http://localhost:8000/api/v1/providers/ask \
  -H "Content-Type: application/json" \
  -d '{"query": "How do I submit a claim?", "session_id": "test"}'
```

---

## 6. Key Files Reference

| Component | Key Files |
|-----------|-----------|
| Clinical PPH | `agents/clinical_pph_agent.py`, `agents/clinical_grounding.py` |
| Providers RAG | `providers_rag/service.py`, `providers_rag/safety.py`, `providers_rag/grounding.py` |
| Customer/States | `agents/customer_agent.py`, `state_configs/*.json`, `state_kb/registry.py` |
| Routers | `api/v1/clinical_pph/router.py`, `api/v1/providers/kb.py`, `api/v1/states/*.py` |
| Shared | `agents/base.py`, `agents/schemas.py`, `services/conversation_manager.py` |

---

## 7. Commit History

Recent safety improvements:
- `Clinical PPH: add grounded response guardrails`
- `Providers RAG: tighten refusal + domain boundaries`
- `Customer agent: enforce state isolation + config-driven prompts`
