# Phase 1 Discovery Report: Chatbot Architecture Analysis

## Executive Summary

This report documents the current implementation of the three main chatbot experiences in the HIVA codebase, their routing structure, response schemas, and areas requiring enhancement for the "world-class, zero-hallucination" upgrade.

---

## 1. Chatbot Implementations

### A. Clinical PPH Chatbot (Highest Priority)

| Attribute | Value |
|-----------|-------|
| **Router File** | `services/ai/app/api/v1/clinical_pph/router.py` |
| **Service File** | `services/ai/clinical_pph/service.py` |
| **KB ID** | `clinical_pph` |
| **Display Name** | `Clinical PPH (Postpartum Hemorrhage)` |

**Endpoints:**
```
POST /api/v1/clinical-pph/ask
POST /api/v1/clinical-pph/stream
GET  /api/v1/clinical-pph/health
```

**Current Response Schema:**
```json
{
  "answer": "string",
  "session_id": "string",
  "kb_id": "clinical_pph",
  "kb_name": "Clinical PPH (Postpartum Hemorrhage)"
}
```

**Issues Identified:**
- No citation output (citations are stripped by regex post-processing)
- No confidence score
- No evidence validation before response
- Falls back silently when no context found
- No structured refusal mechanism

---

### B. Provider Chatbot (Most Mature Implementation)

| Attribute | Value |
|-----------|-------|
| **Router File** | `services/ai/app/providers_rag/router.py` |
| **Service File** | `services/ai/app/providers_rag/service.py` |
| **Schemas File** | `services/ai/app/providers_rag/schemas.py` |
| **KB ID** | `providers` |

**Endpoints:**
```
POST /api/v1/providers/ask
POST /api/v1/providers/stream
GET  /api/v1/providers/health
POST /api/v1/providers/ingest
POST /api/v1/providers          (backward compat)
```

**Current Response Schema (QueryResponse):**
```json
{
  "answer": "string",
  "confidence": "high|medium|low|none",
  "confidence_score": 0.0-1.0,
  "is_grounded": true|false,
  "is_refusal": true|false,
  "session_id": "string",
  "citations": [
    {"text": "string", "source": "string", "relevance_score": 0.0-1.0}
  ],
  "processing_time_ms": 0.0,
  "kb_id": "providers",
  "kb_name": "Providers"
}
```

**Strengths:**
- Has structured `ConfidenceLevel` enum (HIGH, MEDIUM, LOW, NONE)
- Has citation support with relevance scores
- Has `is_grounded` and `is_refusal` flags
- Has query classification (greeting, thanks, ambiguous, off-topic)
- Has `SafetyGate` for retrieval validation
- Has `GroundedGenerator` for strictly grounded answers

**Reference Implementation:** This is the model to follow for other chatbots.

---

### C. Customer/State Chatbots (9 States)

| Attribute | Value |
|-----------|-------|
| **Factory File** | `services/ai/app/api/v1/kb_factory.py` |
| **Registry File** | `services/ai/app/state_kb/registry.py` |
| **Service File** | `services/ai/app/state_kb/service.py` |
| **Retriever File** | `services/ai/app/state_kb/retriever.py` |

**State Router Files:**
```
services/ai/app/api/v1/states/adamawa.py
services/ai/app/api/v1/states/fct.py
services/ai/app/api/v1/states/kano.py
services/ai/app/api/v1/states/zamfara.py
services/ai/app/api/v1/states/kogi.py
services/ai/app/api/v1/states/osun.py
services/ai/app/api/v1/states/rivers.py
services/ai/app/api/v1/states/sokoto.py
services/ai/app/api/v1/states/kaduna.py
```

**Endpoints (per state):**
```
POST /api/v1/states/{state_id}/ask
POST /api/v1/states/{state_id}/stream
GET  /api/v1/states/{state_id}/health
```

**Current Response Schema:**
```json
{
  "answer": "string",
  "session_id": "string",
  "kb_id": "string",
  "kb_name": "string"
}
```

**Issues Identified:**
- No citation output
- No confidence score
- No evidence validation
- No structured refusal
- Same issues as Clinical PPH

---

## 2. Zamfara State Routing Pattern

### How State Routers Are Implemented

Each state file is a simple one-liner that delegates to the factory:

**File: `services/ai/app/api/v1/states/zamfara.py`**
```python
from app.api.v1.kb_factory import build_kb_router

router = build_kb_router(kb_id="zamfara", prefix="/states/zamfara", tag="state:zamfara")
```

### Registry Definition

**File: `services/ai/app/state_kb/registry.py`**
```python
@dataclass(frozen=True)
class KBDef:
    kb_id: str
    display_name: str
    sources: tuple[Path, ...]

def get_kbs() -> dict[str, KBDef]:
    kbs = {
        "zamfara": KBDef("zamfara", "Zamfara State", (state_base / "zamfara",)),
        # ... other states
    }
    return kbs
```

### Main App Registration

**File: `services/ai/app/main.py`**
```python
from .api.v1.states.zamfara import router as zamfara_router
app.include_router(zamfara_router, prefix="/api/v1")
```

### KB Data Sources

```
services/ai/app/rag/faqs/branches/{state_id}/   # State FAQs
services/ai/app/rag/faqs/providers/              # Provider FAQs
```

---

## 3. Prompt Location

### Primary Prompt: `conversation_manager.py`

**File: `services/ai/app/services/conversation_manager.py`**
**Method: `get_context_for_llm()`**

```python
anti_hallucination_instruction = """
CRITICAL RESPONSE GUIDELINES:

1. BE POLITE, FRIENDLY, AND CONVERSATIONAL...
2. ANSWER CONFIDENTLY when information is in the knowledge base below...
3. DO NOT include in your response:
   - Source citations, references, or attributions...
4. WRITE NATURALLY as if you are a knowledgeable, friendly assistant...
5. ONLY say "I don't have that information" if the knowledge base truly does not contain relevant information...
...
"""
```

**Issue:** The prompt explicitly tells the LLM NOT to include citations, which conflicts with the zero-hallucination requirement.

---

## 4. RAG Retrieval & Citation Locations

### State KB Retrieval

| Component | File | Function |
|-----------|------|----------|
| Service | `app/state_kb/service.py` | `StateKBService.retrieve_async()` |
| Retriever | `app/state_kb/retriever.py` | `retrieve(kb_id, query, k)` |
| Store | `app/state_kb/store.py` | `get_or_create_collection()` |

**Output:** Plain text context string (no structured citations)

### Provider RAG Retrieval

| Component | File | Function |
|-----------|------|----------|
| Service | `app/providers_rag/service.py` | `ProviderRAGService.query()` |
| Retriever | `app/providers_rag/retriever.py` | `HybridRetriever.retrieve_async()` |
| Generator | `app/providers_rag/generator.py` | `GroundedGenerator.generate()` |
| Safety | `app/providers_rag/safety.py` | `SafetyGate.validate_retrieval()` |

**Output:** Structured `QueryResult` with citations array

### Clinical PPH Retrieval

| Component | File | Function |
|-----------|------|----------|
| Service | `clinical_pph/service.py` | `clinical_pph_service.retrieve_async()` |
| Retriever | `clinical_pph/retriever.py` | Retrieval logic |
| Store | `clinical_pph/store.py` | `get_or_create_collection()` |

**Output:** Plain text context string (no structured citations)

### Standalone Zamfara RAG (Advanced)

| Component | File | Function |
|-----------|------|----------|
| Pipeline | `zamfara_rag/main.py` | Main orchestrator |
| Hallucination Guard | `zamfara_rag/evaluation/hallucination_guard.py` | `HallucinationGuard.verify()` |

**Note:** This has a sophisticated hallucination verification system that is NOT integrated into the main state chatbots.

---

## 5. Current Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────┐
│                         FastAPI Main App                            │
│                    services/ai/app/main.py                          │
└─────────────────────────────────────────────────────────────────────┘
                                   │
        ┌──────────────────────────┼──────────────────────────┐
        │                          │                          │
        ▼                          ▼                          ▼
┌───────────────┐      ┌───────────────┐      ┌───────────────────────┐
│ Clinical PPH  │      │   Provider    │      │   State Chatbots      │
│    Router     │      │    Router     │      │   (9 states)          │
│               │      │               │      │                       │
│ /clinical-pph │      │ /providers    │      │ /states/{state_id}    │
└───────┬───────┘      └───────┬───────┘      └───────────┬───────────┘
        │                      │                          │
        ▼                      ▼                          ▼
┌───────────────┐      ┌───────────────┐      ┌───────────────────────┐
│ clinical_pph/ │      │providers_rag/ │      │     kb_factory.py     │
│  service.py   │      │  service.py   │      │  build_kb_router()    │
│               │      │               │      │                       │
│ NO citations  │      │ HAS citations │      │    NO citations       │
│ NO confidence │      │ HAS confidence│      │    NO confidence      │
└───────┬───────┘      └───────┬───────┘      └───────────┬───────────┘
        │                      │                          │
        ▼                      ▼                          ▼
┌───────────────┐      ┌───────────────┐      ┌───────────────────────┐
│ conversation_ │      │HybridRetriever│      │    state_kb/          │
│  manager.py   │      │SafetyGate     │      │    service.py         │
│               │      │GroundedGen    │      │                       │
│  (prompts)    │      │               │      │  (plain text RAG)     │
└───────────────┘      └───────────────┘      └───────────────────────┘
```

---

## 6. Gap Analysis

| Requirement | Provider RAG | Clinical PPH | State Chatbots |
|-------------|--------------|--------------|----------------|
| Citations in response | ✅ Yes | ❌ No | ❌ No |
| Confidence score | ✅ Yes | ❌ No | ❌ No |
| Evidence validation | ✅ Yes | ❌ No | ❌ No |
| Safe refusal | ✅ Yes | ⚠️ Weak | ⚠️ Weak |
| Query classification | ✅ Yes | ❌ No | ⚠️ Basic |
| Structured schema | ✅ Yes | ❌ No | ❌ No |
| Hallucination guard | ⚠️ Safety gate | ❌ No | ❌ No |
| State-specific config | N/A | N/A | ⚠️ Basic registry |

---

## 7. Key Files to Modify (Phase 2-4)

### Core Agent Modules (New)
```
services/ai/app/agents/
├── __init__.py
├── base.py                    # BaseAgent interface
├── clinical_pph_agent.py      # PPHClinicalAgent
├── provider_agent.py          # ProviderAgent
├── customer_agent.py          # CustomerAgent
└── schemas.py                 # Shared response schemas
```

### State Configuration (New)
```
services/ai/app/state_configs/
├── __init__.py
├── registry.py                # StateRouter/StateRegistry
├── adamawa.yaml
├── fct.yaml
├── kano.yaml
├── zamfara.yaml
├── kogi.yaml
├── osun.yaml
├── rivers.yaml
├── sokoto.yaml
└── kaduna.yaml
```

### Existing Files to Enhance (Not Break)
```
services/ai/app/api/v1/kb_factory.py           # Route through agents
services/ai/app/api/v1/clinical_pph/router.py  # Route through agent
services/ai/app/services/conversation_manager.py # Update prompts
```

---

## 8. Backward Compatibility Requirements

### DO NOT CHANGE:
- Endpoint paths (`/api/v1/states/{state}/ask`, `/api/v1/clinical-pph/ask`, etc.)
- Required response fields (`answer`, `session_id`, `kb_id`, `kb_name`)
- Request payload structure (`query`, `session_id`, `top_k`)

### CAN ADD (Backward Compatible):
- New optional response fields (`citations`, `confidence`, `confidence_score`, `is_grounded`, `is_refusal`)
- New optional request fields
- Internal agent routing (transparent to API consumers)

---

## 9. Recommended Implementation Order

1. **Create base agent interface** (`agents/base.py`)
2. **Create shared response schema** (`agents/schemas.py`) - extends existing with optional fields
3. **Implement PPHClinicalAgent** with evidence validation and citations
4. **Update clinical_pph router** to use agent (no endpoint changes)
5. **Add tests** for clinical PPH zero-hallucination
6. **Implement CustomerAgent** for state chatbots
7. **Create state config system** (`state_configs/`)
8. **Update kb_factory** to route through agent
9. **Implement ProviderAgent** wrapper (already mostly done)
10. **Add state endpoint expansion** via registry

---

## 10. Summary

The Provider RAG implementation (`providers_rag/`) serves as the reference architecture for upgrading the other chatbots. The key gaps are:

1. **Clinical PPH and State chatbots lack:**
   - Structured citations
   - Confidence scoring
   - Evidence validation before response
   - Proper refusal mechanism

2. **The current prompt explicitly disables citations**, which must be revised for clinical safety.

3. **State routing is already factory-based**, making it easy to extend with a config-driven approach.

4. **The Zamfara hallucination guard exists but is isolated** and not integrated into the main chatbot flow.

**Next Step:** Phase 2 - Create agent modules and route through them without changing API contracts.
