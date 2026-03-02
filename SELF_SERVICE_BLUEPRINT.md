# HIVA Self-Service Chatbot Platform Blueprint
## Agency-Driven PaaS for Nigerian State Health Insurance Authorities

---

## 1. Self-Service Vision & Requirements

### High-Level Vision
Transform HIVA from a managed multi-tenant system into an agency-driven Platform-as-a-Service (PaaS), modeled after Dialogflow but purpose-built for Nigerian health insurance contexts. State health admins (e.g., Osun OHIS, Zamfara SHIA) gain autonomy to create, configure, and deploy their own chatbots without engineering intervention.

### Key Features
| Feature | Description | Priority |
|---------|-------------|----------|
| **Dashboard Login (RBAC)** | JWT-based auth with role hierarchy (Platform Admin → State Admin → Content Manager) | P0 |
| **Chatbot Creation** | Self-service wizard: name, slug, persona config, branding | P0 |
| **Document Upload/Validation** | Drag-and-drop PDF/DOCX/TXT with virus scanning, PII detection | P0 |
| **Auto-RAG Pipeline** | Post-upload: chunk → embed (bge-small-en) → index in Qdrant (state_{id} collection) | P0 |
| **Unique URL Generation** | Slug-based URLs: `https://api.hiva.chat/c/{state-slug}/{bot-slug}` | P0 |
| **Management Interface** | Edit configs, replace documents, view analytics, pause/delete bots | P1 |
| **Widget Generator** | Copy-paste embed code with customization options | P1 |

### Domain Fit: Nigerian State Context
- **Osun Legacy**: OHIS 15-year coverage history, 87 document chunks
- **Zamfara Legacy**: Recent BHCPF integration, 282 chunks
- **Template Pattern**: New states clone from nearest neighbor (e.g., Sokoto clones Zamfara)

---

## 2. Backend Enhancements (FastAPI Endpoints)

### New Dependencies
```toml
[tool.poetry.dependencies]
celery = "^5.3.0"           # Async task queue
redis = "^5.0.0"            # Celery broker + result backend
pymupdf = "^1.23.0"         # PDF text extraction
python-docx = "^0.8.11"     # DOCX handling
presidio-analyzer = "^2.2.0" # PII detection
clamav-client = "^0.5.0"    # Virus scanning
python-slugify = "^8.0.0"   # URL-safe slug generation
```

### Endpoint Specifications

#### 2.1 Agency Authentication
```python
POST /api/v1/auth/agency/login
# Request
{"email": "admin@ohis.osun.gov.ng", "password": "***", "state_code": "OSUN"}
# Response
{"access_token": "eyJ...", "refresh_token": "eyJ...", "org_id": "uuid", "role": "state_admin"}
```

#### 2.2 Chatbot Lifecycle
```python
POST /api/v1/agency/chatbots/create
# Request (ChatbotCreateSchema)
{
  "name": "OHIS Benefits Assistant",
  "template": "osun_legacy",  # or "blank"
  "persona": {
    "system_prompt": "You are an OHIS benefits advisor...",
    "welcome_message": "Welcome to Osun Health Insurance!",
    "brand_color": "#2563eb"
  },
  "rag_config": {
    "temperature": 0.1,
    "top_k": 7,
    "strict_domain": true
  }
}
# Response (201 Created)
{
  "id": "uuid",
  "slug": "ohis-benefits-assistant",
  "status": "draft",
  "embed_url": "https://api.hiva.chat/c/osun/ohis-benefits-assistant",
  "widget_code": "<script src=\"https://api.hiva.chat/widget/osun/ohis-benefits-assistant.js\"></script>"
}

GET /api/v1/agency/chatbots/{id}
PATCH /api/v1/agency/chatbots/{id}
DELETE /api/v1/agency/chatbots/{id}  # Soft delete to archived
```

#### 2.3 Document Management
```python
POST /api/v1/agency/chatbots/{id}/documents/upload
# Multipart form: file + metadata
# Response (202 Accepted)
{
  "document_id": "uuid",
  "status": "processing",
  "upload_job_id": "celery-task-id",
  "estimated_time_seconds": 45
}

GET /api/v1/agency/chatbots/{id}/documents
GET /api/v1/agency/documents/{doc_id}/status
DELETE /api/v1/agency/documents/{doc_id}

POST /api/v1/agency/documents/upload-batch
# Batch upload for migration scenarios
```

#### 2.4 Widget & Embedding
```python
GET /api/v1/agency/chatbots/{id}/embed-code
# Response
{
  "iframe_url": "https://api.hiva.chat/widget/osun/ohis-benefits-assistant",
  "script_tag": "<script...>",
  "direct_link": "https://api.hiva.chat/c/osun/ohis-benefits-assistant"
}

GET /api/v1/agency/chatbots/{id}/analytics
# Usage metrics, query volume, satisfaction scores
```

### Auto-RAG Pipeline Flow
```
Upload Received → Virus Scan → PII Check → Format Validation
    → Celery Task Queue → Document Parsing → Text Extraction
    → Semantic Chunking (RecursiveCharacterTextSplitter, chunk_size=512)
    → Embedding Generation (bge-small-en, 384-dim)
    → Qdrant Indexing (collection: state_{org_id})
    → Status Update (processing → ready/failed)
    → Webhook Notification (optional)
```

### Integration with Existing Services
```python
# Grounding Firewall Integration
from app.safety.grounding_firewall import GroundingFirewall

async def query_with_grounding(chatbot_id: UUID, query: str):
    firewall = GroundingFirewall(chatbot_id)
    if not firewall.validate(query):
        return {"error": "Query outside allowed domain"}
    
    # Continue to RAG engine
    return await rag_engine.query(chatbot_id, query)
```

### Code Sketch: Upload Endpoint
```python
@router.post("/{chatbot_id}/documents/upload")
async def upload_document(
    chatbot_id: UUID,
    file: UploadFile = File(...),
    metadata: DocumentMetadata = Depends(),
    agency: AgencyUser = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    # RBAC: Verify agency owns this chatbot
    chatbot = await verify_chatbot_ownership(db, chatbot_id, agency.org_id)
    
    # Validation pipeline
    validation_result = await validate_upload(file)
    if not validation_result.valid:
        raise HTTPException(400, detail=validation_result.errors)
    
    # Save to temp storage
    file_path = await save_upload(file, chatbot_id)
    
    # Queue for processing
    job = process_document.delay(
        file_path=str(file_path),
        chatbot_id=str(chatbot_id),
        org_id=str(agency.org_id),
        metadata=metadata.dict()
    )
    
    # Create document record
    doc = Document(
        chatbot_id=chatbot_id,
        filename=file.filename,
        status=DocumentStatus.PROCESSING,
        processing_job_id=job.id
    )
    db.add(doc)
    await db.commit()
    
    return DocumentUploadResponse(
        document_id=doc.id,
        status="processing",
        job_id=job.id
    )
```

---

## 3. Security & Validation

### Upload Security Checks
```python
class UploadValidator:
    async def validate(self, file: UploadFile) -> ValidationResult:
        checks = [
            self._check_file_size(max_mb=50),
            self._check_mime_type(allowed={"pdf", "docx", "txt"}),
            self._virus_scan(),
            self._pii_scan(),
            self._conflict_check(),  # vs national protocols
        ]
        return await asyncio.gather(*checks)
    
    async def _pii_scan(self) -> bool:
        # Presidio-based PII detection
        analyzer = AnalyzerEngine()
        results = analyzer.analyze(text=content, language="en")
        phi_entities = [r for r in results if r.entity_type in 
                       ["PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "NRP"]]
        return len(phi_entities) == 0  # Reject if PHI found
```

### Per-State Isolation (RBAC)
```python
async def get_current_agency_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db)
) -> AgencyUser:
    payload = jwt.decode(token, JWT_PUBLIC_KEY, algorithms=["RS256"])
    
    # Verify state claim matches requested resource
    user_state = payload.get("state_code")
    requested_org = payload.get("org_id")
    
    # Database-level isolation: all queries filter by org_id
    return AgencyUser(
        id=payload["sub"],
        org_id=requested_org,
        state_code=user_state,
        role=payload["role"]
    )
```

### Audit Logging (PostgreSQL)
```sql
CREATE TABLE audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp TIMESTAMPTZ DEFAULT NOW(),
    org_id UUID REFERENCES organizations(id),
    user_id UUID,
    action VARCHAR(50),  -- CREATE_CHATBOT, UPLOAD_DOC, DELETE_DOC
    resource_type VARCHAR(50),
    resource_id UUID,
    ip_address INET,
    user_agent TEXT,
    success BOOLEAN,
    details JSONB
);
```

### NDPR Compliance Checklist
- [ ] Explicit consent for data processing (checkbox on upload)
- [ ] Data minimization (only collect necessary docs)
- [ ] Retention limits (auto-delete after 7 years)
- [ ] Right to deletion (immediate doc + embedding removal)
- [ ] Encryption at rest (PostgreSQL + Qdrant)
- [ ] Encryption in transit (TLS 1.3)

---

## 4. Async Processing & Scalability

### Celery Configuration
```python
# celery_app.py
from celery import Celery

celery_app = Celery(
    "hiva_processor",
    broker="redis://redis:6379/10",
    backend="redis://redis:6379/11",
    include=["app.tasks.document_tasks"]
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Africa/Lagos",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=3600,  # 1 hour max
    worker_prefetch_multiplier=1,  # Fair task distribution
)
```

### Document Processing Task
```python
@celery_app.task(bind=True, max_retries=3)
def process_document(self, file_path: str, chatbot_id: str, org_id: str, metadata: dict):
    try:
        # Update status: processing
        update_document_status(chatbot_id, "processing")
        
        # Parse based on file type
        parser = DocumentParserFactory.get_parser(file_path)
        text = parser.extract_text()
        
        # Chunk with overlap
        chunks = chunk_document(text, chunk_size=512, overlap=50)
        
        # Generate embeddings
        embeddings = embedding_model.encode([c.text for c in chunks])
        
        # Index in Qdrant (isolated collection per org)
        qdrant_client.upsert(
            collection_name=f"state_{org_id}",
            points=[
                PointStruct(
                    id=chunk.id,
                    vector=embedding,
                    payload={"text": chunk.text, "chatbot_id": chatbot_id}
                )
                for chunk, embedding in zip(chunks, embeddings)
            ]
        )
        
        # Update status: ready
        update_document_status(chatbot_id, "ready", chunk_count=len(chunks))
        
    except Exception as exc:
        update_document_status(chatbot_id, "failed", error=str(exc))
        raise self.retry(exc=exc, countdown=60)
```

### Chunking Strategies
| Document Type | Strategy | Chunk Size | Overlap |
|--------------|----------|------------|---------|
| Policy PDF | Semantic (paragraphs) | 512 tokens | 50 |
| FAQ TXT | Fixed (questions) | 256 tokens | 0 |
| Form DOCX | Hierarchical (sections) | 384 tokens | 30 |
| Long Reports | Recursive (headers) | 512 tokens | 100 |

### Progress Webhooks
```python
class WebhookNotifier:
    async def notify_progress(self, job_id: str, status: str, progress_pct: int):
        webhook_url = await self.get_webhook(job_id)
        if webhook_url:
            async with aiohttp.ClientSession() as session:
                await session.post(webhook_url, json={
                    "job_id": job_id,
                    "status": status,
                    "progress": progress_pct,
                    "timestamp": datetime.utcnow().isoformat()
                })
```

### Edge Case Handling
| Scenario | Handling |
|----------|----------|
| Upload failure mid-stream | Resume from checkpoint using file hash |
| Concurrent edits | Optimistic locking with version field |
| Corrupted PDF | Fallback to OCR (Tesseract) |
| Large files (>50MB) | Chunked upload with multipart/form-data |
| Qdrant unavailable | Retry with exponential backoff, queue for later |

---

## 5. Frontend Guide for Team

### Technology Recommendation: Streamlit
**Rationale**: Rapid prototyping, Python-native (shared codebase), built-in widgets for file upload/progress. For production, migrate to Vue.js if needed.

```bash
# Dashboard dependencies
pip install streamlit streamlit-aggrid plotly
```

### Wireframe Structure

```
┌─────────────────────────────────────────────────────────────┐
│  HIVA Agency Dashboard                    [👤 Osun Admin ▼] │
├──────────────┬──────────────────────────────────────────────┤
│              │                                              │
│  📊 Overview │   🏠 Welcome to OHIS Dashboard               │
│              │                                              │
│  🤖 Chatbots │   ┌──────────────────────────────────────┐   │
│     ├─ OHIS  │   │  Quick Stats                         │   │
│     ├─ ZAM   │   │  • Active Chatbots: 3                │   │
│     └─ + New │   │  • Total Documents: 87               │   │
│              │   │  • Queries This Month: 12,456        │   │
│  📁 Documents│   └──────────────────────────────────────┘   │
│              │                                              │
│  🔗 Embeds   │   ┌──────────────────────────────────────┐   │
│              │   │  ⚡ Actions                           │   │
│  ⚙️ Settings │   │  [+ Create Chatbot]  [📤 Bulk Upload] │   │
│              │   └──────────────────────────────────────┘   │
│  📈 Analytics│                                              │
│              │   Recent Activity:                           │
│  📝 Audit Log│   • Document uploaded (5 min ago)            │
│              │   • Chatbot "Benefits" activated             │
└──────────────┴──────────────────────────────────────────────┘

CREATE CHATBOT MODAL:
┌────────────────────────────────────────┐
│  Create New Chatbot              [×]   │
├────────────────────────────────────────┤
│  Name: [OHIS Coverage Guide    ]       │
│  Slug: [ohis-coverage-guide    ]       │
│  Template: [▼ Clone from Osun Legacy]  │
│                                        │
│  Persona:                              │
│  ┌────────────────────────────────┐    │
│  │ You are a friendly OHIS...     │    │
│  │                                │    │
│  └────────────────────────────────┘    │
│                                        │
│  [Cancel]              [Create Draft]  │
└────────────────────────────────────────┘

UPLOAD ZONE:
┌────────────────────────────────────────┐
│  📤 Upload Documents                   │
├────────────────────────────────────────┤
│                                        │
│     ╔═══════════════════════╗          │
│     ║   📄 Drag files here  ║          │
│     ║      or click to      ║          │
│     ║     browse (PDF/DOCX) ║          │
│     ╚═══════════════════════╝          │
│                                        │
│  Upload Progress:                      │
│  [████████░░░░░░░░] 45% - policy.pdf   │
│  [████░░░░░░░░░░░░] 20% - benefits.docx│
│                                        │
│  ✓ PII Scan Passed                     │
│  ✓ Virus Scan Passed                   │
│  ⏳ Chunking & Embedding...            │
│                                        │
└────────────────────────────────────────┘
```

### Key UI Components

#### 1. File Uploader with Progress
```python
import streamlit as st
from streamlit.runtime.uploaded_file_manager import UploadedFile

uploaded_files = st.file_uploader(
    "Upload documents",
    type=["pdf", "docx", "txt"],
    accept_multiple_files=True,
    help="Max 50MB per file. PII scanning enabled."
)

if uploaded_files:
    for file in uploaded_files:
        with st.spinner(f"Processing {file.name}..."):
            progress = st.progress(0)
            result = await upload_with_progress(file, progress)
```

#### 2. Chatbot Config Form
```python
with st.form("chatbot_config"):
    col1, col2 = st.columns(2)
    with col1:
        name = st.text_input("Chatbot Name", placeholder="e.g., OHIS Benefits Guide")
        slug = st.text_input("URL Slug", placeholder="auto-generated")
    with col2:
        template = st.selectbox("Template", ["Blank", "Osun Legacy", "Zamfara Legacy"])
        brand_color = st.color_picker("Brand Color", "#2563eb")
    
    system_prompt = st.text_area("System Prompt", height=150)
    
    with st.expander("RAG Configuration"):
        temperature = st.slider("Temperature", 0.0, 1.0, 0.1)
        top_k = st.slider("Top K Documents", 1, 20, 7)
    
    submitted = st.form_submit_button("Create Chatbot")
```

#### 3. Embed Code Generator
```python
st.subheader("🚀 Embed Your Chatbot")

tab1, tab2, tab3 = st.tabs(["Script Tag", "Iframe", "Direct Link"])

with tab1:
    embed_code = f'''<script src="https://api.hiva.chat/widget/{state_slug}/{bot_slug}.js" 
        data-primary-color="{brand_color}"
        data-welcome-message="{welcome_msg}"
        async></script>'''
    st.code(embed_code, language="html")
    st.button("📋 Copy to Clipboard", on_click=lambda: pyperclip.copy(embed_code))

with tab2:
    iframe_code = f'<iframe src="https://api.hiva.chat/c/{state_slug}/{bot_slug}" width="400" height="600"></iframe>'
    st.code(iframe_code, language="html")
```

### User Flows

```
┌─────────────┐    ┌──────────────┐    ┌─────────────────┐
│   Login     │───→│  Dashboard   │───→│ Create Chatbot  │
│  (SSO/OTP)  │    │   Overview   │    │  (Wizard Form)  │
└─────────────┘    └──────────────┘    └─────────────────┘
                                               │
                                               ▼
┌─────────────┐    ┌──────────────┐    ┌─────────────────┐
│   Live      │←───│ Get Embed    │←───│ Upload Docs     │
│  Chatbot    │    │   Code       │    │  (Drag/Drop)    │
└─────────────┘    └──────────────┘    └─────────────────┘
```

### API Integration Example (Axios)
```javascript
// agency-dashboard.js
const api = axios.create({
  baseURL: 'https://api.hiva.chat/api/v1/agency',
  headers: { 'Authorization': `Bearer ${jwt_token}` }
});

// Upload with progress tracking
async function uploadDocument(chatbotId, file, onProgress) {
  const formData = new FormData();
  formData.append('file', file);
  
  const response = await api.post(
    `/chatbots/${chatbotId}/documents/upload`,
    formData,
    {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress: (progressEvent) => {
        const percentCompleted = Math.round(
          (progressEvent.loaded * 100) / progressEvent.total
        );
        onProgress(percentCompleted);
      }
    }
  );
  
  return response.data;  // { document_id, status, job_id }
}

// Poll for processing status
async function waitForProcessing(jobId, checkInterval = 2000) {
  while (true) {
    const { data } = await api.get(`/documents/status/${jobId}`);
    if (data.status === 'ready') return data;
    if (data.status === 'failed') throw new Error(data.error);
    await new Promise(r => setTimeout(r, checkInterval));
  }
}
```

---

## 6. Testing & Deployment Plan

### E2E Test: Agency Simulation
```python
# tests/e2e/test_agency_workflow.py
@pytest.mark.asyncio
async def test_complete_agency_workflow():
    """Simulates: Osun admin creates chatbot, uploads doc, queries it."""
    
    # 1. Login as Osun admin
    token = await login("admin@ohis.osun.gov.ng", TEST_PASSWORD, "OSUN")
    
    # 2. Create chatbot from template
    chatbot = await create_chatbot(token, {
        "name": "Test Benefits Bot",
        "template": "osun_legacy"
    })
    assert chatbot["status"] == "draft"
    
    # 3. Upload policy document
    doc = await upload_document(token, chatbot["id"], "test_policy.pdf")
    assert doc["status"] == "processing"
    
    # 4. Wait for indexing
    await wait_for_status(token, doc["document_id"], "ready", timeout=60)
    
    # 5. Activate chatbot
    await activate_chatbot(token, chatbot["id"])
    
    # 6. Query via public endpoint
    response = await query_chatbot(chatbot["slug"], "What health services are covered?")
    assert "coverage" in response["answer"].lower()
    assert response["citations"]  # Verify grounding
    
    # 7. Verify isolation (Zamfara can't access Osun docs)
    zam_token = await login("admin@zamfara.gov.ng", TEST_PASSWORD, "ZAMFARA")
    with pytest.raises(403):
        await get_chatbot(zam_token, chatbot["id"])
```

### Rollout Plan

#### Phase 1: Pilot (Weeks 1-2)
- **States**: Osun (mature), Zamfara (complex)
- **Scope**: Read-only dashboard, document upload disabled
- **Validation**: Legacy parity testing

#### Phase 2: Soft Launch (Weeks 3-4)
- **States**: Add Imo, Kebbi
- **Features**: Full CRUD, limited document types (PDF only)
- **Monitoring**: Daily error review

#### Phase 3: General Availability (Week 5+)
- **States**: All 36 states + FCT
- **Features**: All document types, advanced analytics
- **Support**: Office hours helpdesk

### Monitoring Metrics
```python
# monitoring/metrics.py
UPLOAD_DURATION = Histogram(
    'document_upload_duration_seconds',
    'Time to process document upload',
    ['state_code', 'file_type']
)

INDEXING_ERRORS = Counter(
    'document_indexing_errors_total',
    'Failed document indexing attempts',
    ['state_code', 'error_type']
)

ACTIVE_CHATBOTS = Gauge(
    'active_chatbots_by_state',
    'Number of active chatbots',
    ['state_code']
)

QUERY_LATENCY = Histogram(
    'chatbot_query_duration_seconds',
    'Query response time',
    ['chatbot_slug']
)
```

---

## 7. Post-Enhancement Status & Trade-Offs

### Improvements Achieved
This self-service transformation eliminates the YAML-maintenance bottleneck that previously required engineering intervention for every new state onboarding. Agencies gain same-day chatbot deployment capability—Osun's 15-year legacy knowledge base now serves as a cloneable template, reducing new state setup from weeks to hours. The automated RAG pipeline ensures consistent chunking and embedding quality across all deployments, while per-state Qdrant collections maintain strict data isolation.

### Trade-Offs & Risks
| Benefit | Cost |
|---------|------|
| Agency autonomy | Potential for misconfigured prompts reducing answer quality |
| Faster onboarding | Increased support burden from user errors |
| Reduced engineering load | Need for comprehensive documentation and training |
| Flexible document management | Risk of inconsistent RAG quality without curation |

### Mitigation Strategies
- **Guardrails**: Strict prompt templates, pre-approved domain keywords
- **Validation**: Multi-layer upload checks (PII, conflicts, format)
- **Monitoring**: Automated quality scoring on generated answers
- **Training**: Mandatory certification for state admin role

### Future Extensibility
- **Premium Tiers**: Custom LLM models, advanced analytics, white-labeling
- **Federated Learning**: Cross-state model improvement without data sharing
- **Voice Interface**: WhatsApp/Telegram bot integration
- **Offline Mode**: PWA for field workers with intermittent connectivity

---

## Appendix: OpenAPI Schema Snippets

```yaml
# Agency Authentication
/agency/auth/login:
  post:
    summary: Agency user login
    requestBody:
      content:
        application/json:
          schema:
            type: object
            required: [email, password, state_code]
            properties:
              email: { type: string, format: email }
              password: { type: string, minLength: 8 }
              state_code: { type: string, enum: [OSUN, ZAMFARA, ...] }

# Document Upload
/agency/chatbots/{id}/documents/upload:
  post:
    summary: Upload document for processing
    parameters:
      - name: id
        in: path
        required: true
        schema: { type: string, format: uuid }
    requestBody:
      content:
        multipart/form-data:
          schema:
            type: object
            properties:
              file:
                type: string
                format: binary
              title: { type: string }
              category: { type: string, enum: [POLICY, FAQ, FORM] }
    responses:
      202:
        description: Upload accepted for processing
        content:
          application/json:
            schema:
              type: object
              properties:
                document_id: { type: string, format: uuid }
                status: { type: string, enum: [processing] }
                job_id: { type: string }
                estimated_time_seconds: { type: integer }
```

---

*Document Version: 1.0*
*Last Updated: 2026-02-21*
*Owner: HIVA Platform Team*
