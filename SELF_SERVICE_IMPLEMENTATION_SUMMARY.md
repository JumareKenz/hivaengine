# HIVA Self-Service Implementation Summary

## Overview
This document summarizes the implementation of the HIVA Self-Service Platform, transforming the managed multi-tenant system into an agency-driven PaaS for Nigerian State Health Insurance Authorities.

---

## Files Created/Modified

### 1. Blueprint Document
- **`SELF_SERVICE_BLUEPRINT.md`** - Comprehensive 1800+ word blueprint covering:
  - Vision and requirements
  - Backend API specifications
  - Security and validation strategy
  - Async processing architecture
  - Frontend guide with wireframes
  - Testing and deployment plan
  - Trade-offs and future extensibility

### 2. Backend Implementation

#### New Schemas (`app/schemas/agency.py`)
- `AgencyUserLogin/Response` - Authentication schemas
- `AgencyChatbotCreate/Response` - Chatbot creation
- `DocumentUpload/StatusResponse` - Document management
- `EmbedCodeResponse` - Widget generation
- `ValidationResult` - Security validation
- Processing progress tracking

#### New API Endpoints (`app/api/v1/agency.py`)
| Endpoint | Method | Description |
|----------|--------|-------------|
| `/agency/auth/login` | POST | Agency user authentication |
| `/agency/chatbots/create` | POST | Create chatbot from template |
| `/agency/chatbots` | GET | List organization's chatbots |
| `/agency/chatbots/{id}` | GET | Get chatbot details |
| `/agency/chatbots/{id}/documents/upload` | POST | Upload document (async) |
| `/agency/documents/{id}/status` | GET | Check processing status |
| `/agency/chatbots/{id}/embed-code` | GET | Get widget embed code |
| `/agency/chatbots/{id}/activate` | POST | Activate chatbot |
| `/agency/chatbots/{id}/pause` | POST | Pause chatbot |
| `/agency/templates` | GET | List available templates |

#### Document Processing Tasks (`app/tasks/document_tasks.py`)
- Full RAG pipeline implementation
- PDF parsing (PyMuPDF)
- DOCX parsing (python-docx)
- Semantic chunking with overlap
- Embedding generation
- Qdrant indexing per-state
- Progress tracking and error handling

#### Security Validation (`app/services/validation_service.py`)
- File size and MIME type validation
- Virus/malware pattern detection
- PII detection (Nigerian phone, NIN, BVN, email patterns)
- National protocol conflict detection
- Extensible validation framework

#### Audit Logging (`app/models/audit_log.py`)
- Comprehensive audit trail
- NDPR compliance fields (consent, retention)
- Structured JSONB for flexible details
- Helper methods for common actions

#### Router Integration (`app/api/v1/router.py`)
- Agency router included in main API

#### Models (`app/models/__init__.py`)
- Added AuditLog to exports

### 3. Frontend Implementation

#### Streamlit Dashboard (`dashboard/app.py`)
Complete self-service portal with:
- **Login Page**: JWT-based authentication
- **Dashboard Overview**: Metrics and quick actions
- **Chatbot List**: Manage existing chatbots
- **Create Chatbot**: Wizard with templates
- **Document Upload**: Drag-and-drop with validation
- **Analytics**: Usage charts and insights
- **Settings**: Organization profile

#### Dashboard Dependencies (`dashboard/requirements.txt`)
- Streamlit and extensions
- Plotly for visualizations
- Requests for API integration

### 4. Testing

#### E2E Tests (`tests/e2e/test_agency_workflow.py`)
- Complete workflow test (Osun scenario)
- State isolation verification
- Document validation tests
- Chatbot lifecycle tests
- Security compliance tests
- PII detection tests

### 5. Deployment

#### Deployment Script (`scripts/deploy_self_service.sh`)
- Prerequisite checks
- Database migrations
- Celery worker management
- Dashboard deployment
- NGINX configuration
- Health checks
- Production-grade systemd services

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    Agency User (Browser)                     │
└────────────────────┬────────────────────────────────────────┘
                     │
                     ▼
┌─────────────────────────────────────────────────────────────┐
│              Streamlit Dashboard (Port 8501)                │
│  - Login/Auth  - Create Bot  - Upload Docs  - Analytics     │
└────────────────────┬────────────────────────────────────────┘
                     │ REST API
                     ▼
┌─────────────────────────────────────────────────────────────┐
│              FastAPI Platform (Port 8400)                    │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐  │
│  │   Agency    │  │  Documents  │  │   Widget/Public     │  │
│  │   Router    │  │   Router    │  │      Endpoints      │  │
│  └──────┬──────┘  └──────┬──────┘  └─────────────────────┘  │
│         │                │                                   │
│         └────────────────┼─────────────────┐                 │
│                          ▼                 │                 │
│  ┌─────────────────────────────────────┐  │                 │
│  │   Validation & Security Layer       │  │                 │
│  │   - File validation  - PII scan     │  │                 │
│  │   - Virus detection  - Protocol chk │  │                 │
│  └─────────────────┬───────────────────┘  │                 │
│                    │                      │                 │
└────────────────────┼──────────────────────┼─────────────────┘
                     │                      │
                     ▼                      ▼
        ┌──────────────────────┐  ┌──────────────────┐
        │   Celery Workers     │  │   PostgreSQL     │
        │  - Document process  │  │  - Chatbot data  │
        │  - Analytics tasks   │  │  - Audit logs    │
        └──────────┬───────────┘  └──────────────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │   Qdrant Vector DB   │
        │  - state_{org_id}    │
        │    collections       │
        └──────────────────────┘
```

---

## Key Features Implemented

### 1. Agency Self-Service
- State health admins can create chatbots without engineering
- Template-based creation (Osun, Zamfara, Imo, Kebbi legacies)
- Unique slug generation for URLs
- Widget embed code generation

### 2. Auto-RAG Pipeline
- Document upload triggers async processing
- PDF/DOCX/TXT support
- Semantic chunking with configurable overlap
- bge-small-en embeddings (384-dim)
- Per-state Qdrant collection isolation

### 3. Security & Compliance
- File size limits (50MB)
- MIME type validation
- PII detection (phone, NIN, BVN, email)
- National protocol conflict detection
- Audit logging with NDPR retention

### 4. State Isolation
- Strict RBAC enforcement
- Organization-scoped queries
- 404 on unauthorized access (prevents ID enumeration)
- Per-state vector collections

### 5. Monitoring & Observability
- Document processing progress tracking
- Celery task monitoring
- Audit trail for compliance
- Analytics dashboard

---

## Deployment Instructions

### Development
```bash
# 1. Start services
docker-compose up -d

# 2. Run migrations
cd services/ai/chatbot_platform
alembic upgrade head

# 3. Start Celery workers
celery -A celery_app worker -Q documents --loglevel=info

# 4. Start dashboard
streamlit run dashboard/app.py
```

### Production
```bash
# Run deployment script
./services/ai/chatbot_platform/scripts/deploy_self_service.sh production

# Verify health
curl https://api.hiva.chat/api/v1/health
curl https://dashboard.hiva.chat
```

---

## API Usage Examples

### Create Chatbot
```bash
curl -X POST https://api.hiva.chat/api/v1/agency/chatbots/create \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "OHIS Benefits Guide",
    "template": "osun_legacy",
    "persona": {"welcome_message": "Welcome to OHIS!"}
  }'
```

### Upload Document
```bash
curl -X POST https://api.hiva.chat/api/v1/agency/chatbots/$CHATBOT_ID/documents/upload \
  -H "Authorization: Bearer $API_KEY" \
  -F "file=@policy.pdf" \
  -F "title=2024 Policy Document" \
  -F "category=policy"
```

### Check Status
```bash
curl https://api.hiva.chat/api/v1/agency/documents/$DOC_ID/status \
  -H "Authorization: Bearer $API_KEY"
```

---

## Monitoring

### Celery Workers
```bash
# Check worker status
celery -A celery_app inspect active

# View logs
tail -f /var/log/hiva/celery-documents.log
```

### Metrics
- Document upload duration
- Processing success/failure rates
- Query latency by chatbot
- Active chatbots by state

---

## Trade-offs & Limitations

| Decision | Rationale |
|----------|-----------|
| Streamlit vs Vue.js | Streamlit for rapid MVP; Vue.js for production scale |
| SQLite → PostgreSQL | Already using PostgreSQL with pgvector |
| Sync file upload → Async Celery | Large documents require background processing |
| Simple RBAC vs ABAC | Sufficient for current 36-state scale |
| PII regex vs LLM | Faster, no external API dependency |

---

## Future Enhancements

### Phase 2 (Short-term)
- [ ] Real-time document processing progress (WebSockets)
- [ ] Advanced analytics (conversation quality, drop-off rates)
- [ ] Batch document operations
- [ ] Custom prompt templates

### Phase 3 (Long-term)
- [ ] Vue.js dashboard rewrite
- [ ] Multi-language support (Hausa, Yoruba, Igbo)
- [ ] WhatsApp integration
- [ ] Federated learning across states
- [ ] AI-powered document curation

---

## Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| State onboarding time | < 1 day | Time from signup to active chatbot |
| Document processing | < 2 min | 95th percentile for 10MB PDF |
| Chatbot activation rate | > 80% | % of draft chatbots activated |
| Support tickets | < 5/month | Per state after initial training |
| System uptime | > 99.5% | Including scheduled maintenance |

---

## Support

- **Documentation**: `/opt/hiva/docs/`
- **API Docs**: `https://api.hiva.chat/api/docs`
- **Dashboard**: `https://dashboard.hiva.ng`
- **Support Email**: support@hiva.ng

---

*Implementation Date: 2026-02-21*
*Version: 1.0*
*Owner: HIVA Platform Team*
