# HIVA Chatbot Platform

**Production-grade, multi-tenant chatbot lifecycle management with RAG-powered Q&A for health insurance agencies.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.109+-00a393.svg)](https://fastapi.tiangolo.com)
[![SQLAlchemy 2.0](https://img.shields.io/badge/SQLAlchemy-2.0+-D71F00.svg)](https://docs.sqlalchemy.org)
[![pgvector](https://img.shields.io/badge/pgvector-enabled-green.svg)](https://github.com/pgvector/pgvector)
[![License](https://img.shields.io/badge/license-Proprietary-red.svg)](LICENSE)

## Overview

The HIVA Chatbot Platform enables state health insurance agencies to create, deploy, and manage AI-powered chatbots with document-grounded Q&A capabilities. Built with a 5-layer safety pipeline and 3-tier authentication architecture.

### Key Features

| Feature | Description |
|---------|-------------|
| **Multi-Tenancy** | Organization-based isolation with per-org API keys |
| **Chatbot Lifecycle** | Draft → Active → Paused → Archived workflow |
| **Document Intelligence** | PDF/DOCX/TXT/CSV/HTML ingestion with semantic chunking |
| **Hybrid RAG** | pgvector (cosine) + tsvector (BM25) with Reciprocal Rank Fusion |
| **5-Layer Safety** | Query classification → Hybrid retrieval → Confidence gating → Grounded generation → Response validation |
| **Embedding Model** | BAAI/bge-small-en-v1.5 (384-dimensional vectors) |
| **3-Tier Auth** | Public (slug-based) / Org Admin (API key) / Platform Admin (master key) |
| **Async Architecture** | SQLAlchemy 2.0 async ORM with connection pooling |
| **Background Processing** | Celery + Redis for document processing |
| **Analytics** | Usage metrics, confidence tracking, knowledge gaps |

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         HIVA Chatbot Platform                               │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌──────────────────┐  ┌──────────────────┐  ┌──────────────────────────┐  │
│  │  Public API      │  │  Org Admin API   │  │  Platform Admin API      │  │
│  │  ───────────     │  │  ─────────────   │  │  ────────────────────    │  │
│  │  POST /chat/{slg}│  │  POST /chatbots  │  │  POST /organizations     │  │
│  │  WS /chat/{slg}  │  │  POST /documents │  │  GET /billing/plans      │  │
│  │  GET /widget/*   │  │  GET /analytics  │  │  POST /organizations/... │  │
│  └────────┬─────────┘  └────────┬─────────┘  └───────────┬──────────────┘  │
│           │                     │                        │                 │
│           └─────────────────────┼────────────────────────┘                 │
│                                 │                                          │
│  ┌──────────────────────────────┴──────────────────────────────────────┐  │
│  │                         Service Layer                                │  │
│  │  ┌──────────────┐ ┌──────────────┐ ┌──────────────┐ ┌─────────────┐ │  │
│  │  │ RAG Engine   │ │ Doc Processor│ │ LLM Client   │ │ Analytics   │ │  │
│  │  │ (5-layer)    │ │ (Celery)     │ │ (Groq→RunPod │ │ Service     │ │  │
│  │  └──────────────┘ └──────────────┘ └──────────────┘ └─────────────┘ │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                                                           │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │                        Safety Pipeline                              │  │
│  │  Query Classifier → Grounding Firewall → Security Filter → Integrity│  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                                                           │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │                        Data Layer                                   │  │
│  │  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────────┐  │  │
│  │  │ PostgreSQL   │  │ Redis        │  │ pgvector (384d)          │  │  │
│  │  │ (Primary DB) │  │ (Celery)     │  │ (Vector Store)           │  │  │
│  │  └──────────────┘  └──────────────┘  └──────────────────────────┘  │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│                                                                           │
└───────────────────────────────────────────────────────────────────────────┘
```

## Quick Start

### Option 1: Docker Compose (Recommended)

```bash
cd /opt/hiva/services/ai/chatbot_platform

# Copy and configure environment
cp .env.example .env
# Edit .env with your settings

# Start all services
docker-compose up -d

# Run database migrations
docker-compose exec chatbot-platform alembic upgrade head

# Create initial platform admin (optional)
docker-compose exec chatbot-platform python -c "
from app.core.security import generate_api_key
raw, prefix = generate_api_key()
print(f'Generated API key: {raw}')
"

# Access the service
curl http://localhost:8400/
```

### Option 2: Local Development

#### Prerequisites

- Python 3.11+
- PostgreSQL 15+ with pgvector extension
- Redis 7+

#### Installation

```bash
cd /opt/hiva/services/ai/chatbot_platform

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Set up database
# 1. Create PostgreSQL database
# 2. Enable pgvector: CREATE EXTENSION IF NOT EXISTS vector;
# 3. Run migrations:
alembic upgrade head

# Start Redis (in another terminal)
redis-server

# Start Celery worker (in another terminal)
celery -A celery_app worker --loglevel=info

# Run the service
uvicorn main:app --host 0.0.0.0 --port 8400 --reload
```

## Configuration

### Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DATABASE_URL` | Yes | - | Async PostgreSQL connection string |
| `DATABASE_URL_SYNC` | Yes | - | Sync connection for Alembic |
| `REDIS_URL` | Yes | - | Redis connection for caching |
| `CELERY_BROKER_URL` | Yes | - | Celery broker (Redis) |
| `PLATFORM_ADMIN_KEY` | Yes | - | Master key for platform admin |
| `GROQ_API_KEY` | No | - | Groq API key (primary LLM) |
| `RUNPOD_API_URL` | No | - | RunPod endpoint (fallback) |
| `RUNPOD_API_KEY` | No | - | RunPod API key |
| `ENVIRONMENT` | No | `development` | development/staging/production |

### Embedding Model

The platform uses **BAAI/bge-small-en-v1.5** (384 dimensions):

- Optimized for semantic search
- Fast inference (~50ms/query on CPU)
- Small footprint (~130MB)
- Normalized embeddings for cosine similarity

## API Usage

### 1. Create Organization (Platform Admin)

```bash
curl -X POST http://localhost:8400/api/v1/organizations \
  -H "X-Platform-Key: $PLATFORM_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Zamfara State Health",
    "state_code": "ZAM",
    "contact_email": "admin@zamfara.gov.ng",
    "max_chatbots": 5
  }'
```

Response:
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "name": "Zamfara State Health",
  "slug": "zamfara-state-health",
  "state_code": "ZAM",
  "contact_email": "admin@zamfara.gov.ng",
  "is_active": true,
  "max_chatbots": 5,
  "created_at": "2025-01-01T00:00:00Z"
}
```

### 2. Create API Key (Platform Admin)

```bash
curl -X POST http://localhost:8400/api/v1/organizations/{org_id}/api-keys \
  -H "X-Platform-Key: $PLATFORM_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"label": "Production"}'
```

Response:
```json
{
  "id": "660e8400-e29b-41d4-a716-446655440001",
  "key_prefix": "cp_a1b2c3d4",
  "label": "Production",
  "is_active": true,
  "raw_key": "cp_a1b2c3d4e5f6...",
  "created_at": "2025-01-01T00:00:00Z"
}
```

⚠️ **Save the `raw_key` — it's only shown once!**

### 3. Create Chatbot (Org Admin)

```bash
curl -X POST http://localhost:8400/api/v1/chatbots \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "ZAMCHEMA Assistant",
    "system_prompt": "You are a helpful assistant for Zamfara State Health Insurance. Answer questions about enrollment, benefits, and claims using ONLY the provided documents.",
    "welcome_message": "Hello! I'm here to help with your health insurance questions. What can I assist you with?",
    "domain_keywords": ["insurance", "enrollment", "claims", "benefits", "hospital"]
  }'
```

### 4. Upload Document (Org Admin)

```bash
curl -X POST http://localhost:8400/api/v1/chatbots/{chatbot_id}/documents \
  -H "X-API-Key: $API_KEY" \
  -F "file=@/path/to/policy_manual.pdf"
```

Supported formats: PDF, DOCX, TXT, CSV, HTML

### 5. Activate Chatbot (Org Admin)

```bash
curl -X POST http://localhost:8400/api/v1/chatbots/{chatbot_id}/activate \
  -H "X-API-Key: $API_KEY"
```

### 6. Chat (Public)

```bash
curl -X POST http://localhost:8400/api/v1/chat/{slug} \
  -H "Content-Type: application/json" \
  -d '{
    "message": "How do I register for health insurance?",
    "external_user_id": "user_123"
  }'
```

Response:
```json
{
  "conversation_id": "770e8400-e29b-41d4-a716-446655440002",
  "message_id": "880e8400-e29b-41d4-a716-446655440003",
  "answer": "To register for Zamfara State Health Insurance...",
  "confidence_level": "HIGH",
  "confidence_score": 0.85,
  "is_grounded": true,
  "citations": [
    {
      "document_id": "990e8400-e29b-41d4-a716-446655440004",
      "filename": "enrollment_guide.pdf",
      "chunk_index": 5,
      "content_preview": "Citizens can register by visiting...",
      "score": 0.92
    }
  ],
  "retrieval_time_ms": 45,
  "generation_time_ms": 820
}
```

### 7. WebSocket Chat (Streaming)

```javascript
const ws = new WebSocket('ws://localhost:8400/api/v1/chat/{slug}/ws');

ws.onopen = () => {
  ws.send(JSON.stringify({
    message: "How do I file a claim?",
    external_user_id: "user_123"
  }));
};

ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  if (data.type === 'typing') {
    console.log('Assistant is typing...');
  } else if (data.type === 'response') {
    console.log('Answer:', data.answer);
  }
};
```

## RAG Pipeline

The platform implements a 5-layer safety pipeline:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ Layer 1: Query Classifier                                                   │
│ ─────────────────────────                                                   │
│ • Greeting detection → Return welcome message                               │
│ • Off-topic detection → Return fallback (if strict_domain)                  │
│ • Domain keyword matching → Boost relevance                                 │
├─────────────────────────────────────────────────────────────────────────────┤
│ Layer 2: Hybrid Retrieval                                                   │
│ ─────────────────────────                                                   │
│ • Dense: pgvector cosine similarity (70% weight)                            │
│ • Sparse: PostgreSQL tsvector BM25 (30% weight)                             │
│ • Fusion: Reciprocal Rank Fusion (k=60)                                     │
├─────────────────────────────────────────────────────────────────────────────┤
│ Layer 3: Confidence Gating                                                  │
│ ──────────────────────────                                                  │
│ • HIGH (≥0.75): Proceed with generation                                     │
│ • MEDIUM (≥0.6): Proceed with generation                                    │
│ • LOW (≥min_confidence): Proceed with caution                               │
│ • NONE (<min_confidence): Return fallback message                           │
├─────────────────────────────────────────────────────────────────────────────┤
│ Layer 4: Grounded Generation                                                │
│ ────────────────────────────                                                │
│ • Strict system prompt: "Answer ONLY from context"                          │
│ • Retrieved context injected into prompt                                    │
│ • LLM failover: Groq → RunPod → Ollama                                      │
├─────────────────────────────────────────────────────────────────────────────┤
│ Layer 5: Safety Gates                                                       │
│ ─────────────────────                                                       │
│ • Security Filter: Block PII, credentials, admin bypass attempts            │
│ • Integrity Check: Detect truncation, merged words                          │
│ • Grounding Firewall: Verify answer terms appear in context                 │
│ • Retry: Up to 3 attempts if checks fail                                    │
└─────────────────────────────────────────────────────────────────────────────┘
```

## Authentication Tiers

| Tier | Auth Method | Endpoints | Use Case |
|------|-------------|-----------|----------|
| **Public** | Chatbot slug (`/{slug}`) | `GET /chat/{slug}/config`<br>`POST /chat/{slug}`<br>`WS /chat/{slug}/ws` | End users chatting |
| **Org Admin** | `X-API-Key` header | `POST /chatbots`<br>`POST /documents`<br>`GET /analytics` | Organization management |
| **Platform Admin** | `X-Platform-Key` header | `POST /organizations`<br>`POST /billing/plans`<br>`GET /platform/analytics` | Platform administration |

## Project Structure

```
chatbot_platform/
├── main.py                    # FastAPI application entry point
├── celery_app.py              # Celery configuration
├── requirements.txt           # Python dependencies
├── Dockerfile                 # Container image definition
├── docker-compose.yml         # Multi-service orchestration
├── alembic.ini                # Alembic configuration
├── .env.example               # Environment template
│
├── alembic/                   # Database migrations
│   ├── env.py                 # Migration environment
│   └── versions/              # Migration scripts
│
├── app/
│   ├── core/                  # Core infrastructure
│   │   ├── config.py          # Pydantic settings
│   │   ├── database.py        # SQLAlchemy 2.0 async setup
│   │   ├── security.py        # 3-tier authentication
│   │   └── exceptions.py      # Custom exceptions
│   │
│   ├── models/                # SQLAlchemy ORM models
│   │   ├── organization.py    # Organization + API keys
│   │   ├── chatbot.py         # Chatbot lifecycle
│   │   ├── document.py        # Documents + pgvector chunks
│   │   ├── conversation.py    # Messages + conversations
│   │   └── billing.py         # Plans + usage tracking
│   │
│   ├── schemas/               # Pydantic request/response
│   │   ├── organization.py
│   │   ├── chatbot.py
│   │   ├── document.py
│   │   ├── conversation.py
│   │   ├── billing.py
│   │   └── common.py
│   │
│   ├── api/v1/                # REST API endpoints
│   │   ├── router.py          # Route aggregation
│   │   ├── health.py          # Health checks
│   │   ├── organizations.py   # Platform admin
│   │   ├── chatbots.py        # Org admin
│   │   ├── documents.py       # Document management
│   │   ├── conversations.py   # Chat history
│   │   ├── query.py           # Public chat endpoints
│   │   ├── analytics.py       # Usage metrics
│   │   ├── billing.py         # Billing management
│   │   └── widget.py          # Embed widget
│   │
│   ├── services/              # Business logic
│   │   ├── rag_engine.py      # 5-layer RAG pipeline
│   │   ├── embedding_service.py  # BAAI/bge-small-en-v1.5
│   │   ├── llm_client.py      # Groq → RunPod → Ollama
│   │   ├── document_processor.py # PDF/DOCX parsing
│   │   ├── conversation_manager.py
│   │   └── slug_generator.py
│   │
│   ├── safety/                # 5-layer safety
│   │   ├── query_classifier.py
│   │   ├── grounding_firewall.py
│   │   ├── security_filter.py
│   │   └── response_integrity.py
│   │
│   ├── tasks/                 # Celery background tasks
│   │   ├── document_tasks.py
│   │   ├── analytics_tasks.py
│   │   └── cleanup_tasks.py
│   │
│   └── middleware/            # FastAPI middleware
│       ├── rate_limiter.py    # Token bucket algorithm
│       └── request_logger.py
│
└── tests/
    ├── conftest.py            # Pytest fixtures
    ├── unit/                  # Unit tests
    └── integration/           # Integration tests
```

## Testing

```bash
# Run all tests
pytest tests/ -v

# Run with coverage
pytest tests/ --cov=app --cov-report=html

# Run specific test categories
pytest tests/unit/ -v
pytest tests/integration/ -v

# Run with markers
pytest -m "not slow" -v
```

## Deployment

### Production Checklist

- [ ] Change `PLATFORM_ADMIN_KEY` from default
- [ ] Set `ENVIRONMENT=production`
- [ ] Configure `ALLOWED_ORIGINS` for CORS
- [ ] Set up PostgreSQL with pgvector on dedicated instance
- [ ] Configure Redis with persistence
- [ ] Set up Celery workers on separate nodes
- [ ] Enable SSL/TLS termination
- [ ] Configure log aggregation (ELK/Loki)
- [ ] Set up monitoring (Prometheus/Grafana)
- [ ] Configure backup strategy

### Docker Production

```bash
# Build production image
docker build -t hiva/chatbot-platform:latest .

# Run with environment file
docker run -d \
  --name chatbot-platform \
  -p 8400:8400 \
  --env-file .env.production \
  -v uploads:/tmp/chatbot_platform/uploads \
  hiva/chatbot-platform:latest

# Scale workers
docker-compose up -d --scale celery-worker=3
```

### Kubernetes

```yaml
# deployment.yaml snippet
apiVersion: apps/v1
kind: Deployment
metadata:
  name: chatbot-platform
spec:
  replicas: 3
  template:
    spec:
      containers:
      - name: api
        image: hiva/chatbot-platform:latest
        ports:
        - containerPort: 8400
        envFrom:
        - configMapRef:
            name: chatbot-config
        - secretRef:
            name: chatbot-secrets
```

## Monitoring

### Health Endpoints

```bash
# Basic health
curl http://localhost:8400/api/v1/health

# Detailed health (includes DB, Redis checks)
curl http://localhost:8400/api/v1/health/ready
```

### Metrics

The platform exposes Prometheus-compatible metrics at `/metrics`:

- `chatbot_requests_total` - Total requests by endpoint
- `chatbot_response_time_seconds` - Response latency histogram
- `rag_retrieval_time_ms` - Vector search latency
- `rag_confidence_score` - Retrieval confidence distribution

## Troubleshooting

### Common Issues

**Database connection errors:**
```bash
# Verify pgvector is installed
psql -d chatbot_platform -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

**Celery tasks not processing:**
```bash
# Check Redis connection
redis-cli ping

# Restart workers
celery -A celery_app worker --loglevel=info --purge
```

**Embedding model loading slowly:**
- First load downloads ~130MB model from HuggingFace
- Subsequent loads use cached model in `~/.cache/torch/sentence_transformers/`

## Public Ask Gateway (`/api/public/ask/*`)

An unauthenticated, rate-limited public surface for visitors of `ai.hiva.chat` to
ask questions about HIVA and Hayok — and, optionally, scope a question to a
single publicly-listed tenant's RAG chatbot.

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/public/ask/tenants` | Lists opt-in public tenants. `Cache-Control: public, max-age=300`. |
| POST | `/api/public/ask/query`   | General-mode (no `tenant_code`) or scoped-mode Q&A. |
| GET  | `/api/public/ask/health`  | Gateway + Redis health. |

**Request** (`POST /query`):
```json
{"query": "What is HIVA?", "tenant_code": null, "session_id": null}
```
**Response**:
```json
{
  "answer": "...",
  "mode": "general" | "scoped" | "clinical_deflect",
  "tenant_code": null,
  "sources": [],
  "session_id": "opaque-token",
  "latency_ms": 812
}
```

### Modes
- **General** (default): system-prompt-only LLM answer about HIVA, Hayok, supported
  channels, subscription, and high-level tech. No retrieval, no citations. A future
  extension can seed a dedicated `hiva_general` Qdrant collection — see the TODO
  block in `app/services/public_general_handler.py`.
- **Scoped**: when `tenant_code` maps to an `is_active AND is_public_facing` org with
  an `ACTIVE` chatbot, delegates to `rag_engine.query_chatbot()` with
  `session_id=None, redis=None` — this deliberately skips the agentic clinical FSM
  so unauthenticated users cannot trigger clinical reasoning state.
- **Clinical deflection**: any query flagged by `safety.clinical_classifier` returns
  a static deflection to the WhatsApp clinical channel without any LLM call.

### Opting a tenant in

Platform admins flip the flag via the existing organizations endpoint:
```bash
curl -X PATCH "$API/api/v1/organizations/$ORG_ID" \
  -H "X-Platform-Key: $PLATFORM_ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"is_public_facing": true}'
```
The `is_public_facing` column (added by migration `007`) defaults to `false` — no
tenant is exposed until explicitly flipped.

### Rate limiting

Per-IP Redis sliding window on a dedicated DB (default `PUBLIC_ASK_REDIS_DB=6`)
so abusive traffic cannot evict live agent sessions on DB 3. Fails open on Redis
outage. Defaults:
- `PUBLIC_ASK_RATE_PER_MIN` = 20
- `PUBLIC_ASK_RATE_PER_DAY` = 200

### Session context

Opaque `session_id` (`secrets.token_urlsafe(24)`) bound to `sha256(ip + user_agent)`.
TTL 30 min, LIFO-capped to the last 20 turns (`PUBLIC_ASK_MAX_TURNS`). Session
mismatch rebinds transparently (no 401 for casual users).

### Env vars

```
PUBLIC_ASK_ENABLED=true
PUBLIC_ASK_REDIS_DB=6
PUBLIC_ASK_RATE_PER_MIN=20
PUBLIC_ASK_RATE_PER_DAY=200
PUBLIC_ASK_SESSION_TTL_SECONDS=1800
PUBLIC_ASK_MAX_TURNS=20
```

### Migration

```bash
cd services/ai/chatbot_platform
alembic upgrade head   # applies 007_add_is_public_facing
```

### Smoke test

```bash
BASE=http://localhost:8400 \
TENANT=<slug-of-a-public-org> \
./scripts/smoke_public_ask.sh
```

### Nginx (deploy-time, not in code)

Either alias `server_name ai.hiva.chat;` onto the existing 8400 block and
restrict its `location /api/public/ask/` to Port 8400, or create a dedicated
`/etc/nginx/sites-enabled/ai.hiva.chat.conf`. CORS already whitelists
`https://ai.hiva.chat` in `app/core/config.py`.

## License

Copyright © 2025 HIVA Platform. All rights reserved.

---

**Support**: For issues and feature requests, contact the HIVA Platform team.
