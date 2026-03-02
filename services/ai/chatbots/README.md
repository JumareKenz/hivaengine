# HIVA Chatbots - Backend Services

Two separate AI-powered chatbot backends built with FastAPI, designed for healthcare information and provider support.

## Overview

| Service | Port | Purpose | Access |
|---------|------|---------|--------|
| **HIVA Public Chatbot** | 8004 | General health Q&A for the public | No authentication |
| **Provider Chatbot** | 8005 | Claimify/claims assistance for providers | API key required |

---

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                        Client Layer                          │
│              (Web App, Mobile, Third-party)                   │
└───────────────────────┬─────────────────────────────────────┘
                        │
        ┌───────────────┴───────────────┐
        │                               │
        ▼                               ▼
┌───────────────────────┐   ┌───────────────────────┐
│   HIVA Public Bot     │   │   Provider Chatbot    │
│   (Port 8004)         │   │   (Port 8005)         │
├───────────────────────┤   ├───────────────────────┤
│ • Health.gov API      │   │ • RAG Pipeline        │
│ • MedlinePlus API     │   │ • Vector Store        │
│ • Wikipedia Fallback  │   │ • Document Ingestion  │
│ • Rate Limiting       │   │ • Strict Grounding    │
└───────────────────────┘   └───────────────────────┘
        │                               │
        └───────────────┬───────────────┘
                        │
                        ▼
               ┌─────────────────┐
               │   Groq API      │
               │   (LLM)         │
               └─────────────────┘
```

---

## 🚀 Quick Start

### Prerequisites

- Python 3.10+
- Groq API key
- (Optional) Existing provider FAQ documents for Provider Chatbot

### Installation

1. **Navigate to the AI services directory:**
```bash
cd services/ai
```

2. **Install dependencies:**
```bash
pip install -r requirements.txt
pip install rank-bm25  # Additional for Provider Chatbot
```

3. **Configure environment variables:**

Create or edit `.env`:
```env
# Required for both chatbots
GROQ_API_KEY=your_groq_api_key

# Provider Chatbot (optional)
PROVIDER_API_KEY=your_provider_api_key
REQUIRE_API_KEY=true
```

---

## 🤖 HIVA Public Chatbot (Port 8002)

A publicly accessible health information chatbot providing evidence-based answers from authoritative sources.

### Features

- **Public Access**: No authentication required
- **Multi-source Knowledge**: NIH MedlinePlus, Health.gov, Wikipedia
- **Emergency Detection**: Automatically detects and redirects emergencies
- **Rate Limiting**: 10 requests/minute per IP
- **Multi-language**: English, Hausa, Yoruba, Igbo support
- **Medical Disclaimer**: Automatically appended to all responses

### Run

```bash
cd chatbots/hiva_chatbot
uvicorn main:app --host 0.0.0.0 --port 8002 --reload
```

### API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/v1/chat` | POST | Main chat endpoint |
| `/api/v1/health-topic` | POST | Get health topic info |
| `/api/v1/health` | GET | Health check |
| `/api/v1/rate-limit` | GET | Check rate limit status |
| `/api/v1/disclaimer` | GET | Get medical disclaimer |

### Example Request

```bash
curl -X POST http://localhost:8004/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "message": "What are the symptoms of malaria?",
    "include_sources": true
  }'
```

### Response Format

```json
{
  "response": "According to MedlinePlus, malaria symptoms include...",
  "conversation_id": "uuid",
  "message_id": "uuid",
  "confidence": "high",
  "confidence_score": 0.92,
  "sources": [
    {
      "name": "MedlinePlus (NIH)",
      "url": "https://medlineplus.gov/malaria.html",
      "confidence": 0.95
    }
  ],
  "is_medical_emergency": false,
  "includes_disclaimer": true,
  "processing_time_ms": 850
}
```

---

## 🔒 Provider Chatbot (Port 8003)

A specialized RAG-based chatbot for healthcare providers, providing strictly grounded responses about Claimify and claims management.

### Features

- **RAG-based**: Retrieval-Augmented Generation from official docs
- **Hallucination-Free**: Strict grounding in provided documents only
- **Source Citations**: Every response includes document references
- **Document Ingestion**: Upload and manage knowledge base
- **Authentication**: API key required
- **Confidence Scoring**: Clear reliability indicators

### Run

```bash
cd chatbots/provider_chatbot
uvicorn main:app --host 0.0.0.0 --port 8003 --reload
```

### Setup Knowledge Base

1. **Place documents in the knowledge base path:**
```bash
# Default path: services/ai/app/rag/faqs/providers/
# Supported formats: .txt, .md, .json
```

2. **Run ingestion:**
```bash
curl -X POST http://localhost:8005/api/v1/ingest \
  -H "Authorization: Bearer your_api_key" \
  -H "Content-Type: application/json" \
  -d '{"clear_existing": false}'
```

### API Endpoints

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/api/v1/chat` | POST | Yes | Main chat endpoint |
| `/api/v1/ingest` | POST | Yes | Ingest documents |
| `/api/v1/upload` | POST | Yes | Upload single document |
| `/api/v1/health` | GET | No | Health check |
| `/api/v1/knowledge-base/status` | GET | Yes | KB statistics |

### Example Request

```bash
curl -X POST http://localhost:8005/api/v1/chat \
  -H "Authorization: Bearer your_api_key" \
  -H "Content-Type: application/json" \
  -d '{
    "message": "How do I submit a claim?",
    "include_citations": true
  }'
```

### Response Format

```json
{
  "response": "According to the Claims Guide [Document 1], to submit a claim...",
  "conversation_id": "uuid",
  "message_id": "uuid",
  "confidence": "high",
  "confidence_score": 0.85,
  "citations": [
    {
      "text": "Claims must be submitted within 30 days...",
      "source": "claims_guide.txt",
      "relevance_score": 0.92
    }
  ],
  "sources": [
    {
      "document_name": "claims_guide.txt",
      "section": "Section 1",
      "relevance_score": 0.92
    }
  ],
  "is_grounded": true,
  "is_refusal": false,
  "retrieval_count": 3,
  "processing_time_ms": 1200
}
```

---

## 📁 Project Structure

```
services/ai/chatbots/
├── common/                          # Shared utilities
│   ├── __init__.py
│   ├── knowledge_base.py           # External API clients
│   └── rate_limiter.py             # Rate limiting
│
├── hiva_chatbot/                   # Public Health Chatbot
│   ├── app/
│   │   ├── api/
│   │   │   └── router.py           # FastAPI endpoints
│   │   ├── core/
│   │   │   └── config.py           # Settings
│   │   ├── models/
│   │   │   └── schemas.py          # Pydantic models
│   │   └── services/
│   │       ├── chat_service.py     # Main service
│   │       └── conversation_store.py
│   └── main.py                     # Entry point
│
├── provider_chatbot/               # Provider RAG Chatbot
│   ├── app/
│   │   ├── api/
│   │   │   └── router.py           # FastAPI endpoints
│   │   ├── core/
│   │   │   └── config.py           # Settings
│   │   ├── models/
│   │   │   └── schemas.py          # Pydantic models
│   │   ├── rag/
│   │   │   ├── document_store.py   # ChromaDB store
│   │   │   ├── retriever.py        # Hybrid retrieval
│   │   │   └── generator.py        # Response generation
│   │   └── services/
│   │       └── chat_service.py     # Main service
│   └── main.py                     # Entry point
│
└── README.md                       # This file
```

---

## 🧪 Testing

### HIVA Public Chatbot

```bash
# Health check
curl http://localhost:8004/health

# Chat
curl -X POST http://localhost:8004/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "What is health insurance?"}'

# Rate limit status
curl http://localhost:8004/api/v1/rate-limit
```

### Provider Chatbot

```bash
# Health check
curl http://localhost:8005/health

# Check KB status
curl http://localhost:8005/api/v1/knowledge-base/status \
  -H "Authorization: Bearer your_api_key"

# Chat
curl -X POST http://localhost:8005/api/v1/chat \
  -H "Authorization: Bearer your_api_key" \
  -H "Content-Type: application/json" \
  -d '{"message": "How do I check enrollee eligibility?"}'

# Upload document
curl -X POST http://localhost:8005/api/v1/upload \
  -H "Authorization: Bearer your_api_key" \
  -F "file=@faq.txt"
```

---

## 🐳 Docker Deployment

### Build Images

```bash
# HIVA Public Chatbot
docker build -t hiva-public-chatbot -f hiva_chatbot/Dockerfile .

# Provider Chatbot
docker build -t provider-chatbot -f provider_chatbot/Dockerfile .
```

### Run with Docker Compose

```yaml
version: '3.8'

services:
  hiva-chatbot:
    build: ./hiva_chatbot
    ports:
      - "8002:8002"
    environment:
      - GROQ_API_KEY=${GROQ_API_KEY}
      - LOG_LEVEL=INFO
    restart: unless-stopped

  provider-chatbot:
    build: ./provider_chatbot
    ports:
      - "8003:8003"
    volumes:
      - ./provider_docs:/app/knowledge_base
    environment:
      - GROQ_API_KEY=${GROQ_API_KEY}
      - PROVIDER_API_KEY=${PROVIDER_API_KEY}
      - REQUIRE_API_KEY=true
    restart: unless-stopped
```

Run:
```bash
docker-compose up -d
```

---

## ⚙️ Environment Variables

### HIVA Public Chatbot

| Variable | Default | Description |
|----------|---------|-------------|
| `GROQ_API_KEY` | - | **Required** Groq API key |
| `PORT` | 8002 | Service port |
| `RATE_LIMIT_RPM` | 10 | Rate limit (requests/min) |
| `MAX_QUERY_LENGTH` | 500 | Max query length |
| `LOG_LEVEL` | INFO | Logging level |

### Provider Chatbot

| Variable | Default | Description |
|----------|---------|-------------|
| `GROQ_API_KEY` | - | **Required** Groq API key |
| `PROVIDER_API_KEY` | - | API key for authentication |
| `REQUIRE_API_KEY` | true | Require authentication |
| `PORT` | 8003 | Service port |
| `KNOWLEDGE_BASE_PATH` | app/rag/faqs/providers | Document path |
| `COLLECTION_NAME` | provider_claimify_kb | ChromaDB collection |
| `MIN_SIMILARITY_THRESHOLD` | 0.6 | Min retrieval score |

---

## 🔒 Security Considerations

### HIVA Public Chatbot

- **Rate limiting**: Prevents abuse
- **Input sanitization**: Cleans user input
- **Query length limits**: Prevents oversized requests
- **No PII storage**: Conversations are transient
- **Emergency detection**: Redirects emergencies to proper services

### Provider Chatbot

- **Authentication required**: API key validation
- **Input validation**: Strict Pydantic schemas
- **Audit logging**: Track provider queries
- **Document type validation**: Only allowed formats
- **No external knowledge**: Strictly uses provided documents

---

## 📊 Monitoring & Observability

Both services expose:

- **Health endpoints**: `/health` and `/api/v1/health`
- **Structured logging**: JSON format for production
- **Processing time metrics**: In every response
- **Confidence scores**: Track response quality

---

## 🛠️ Troubleshooting

### Common Issues

**Issue**: `No documents in store` (Provider Chatbot)
- **Solution**: Run ingestion: `POST /api/v1/ingest`

**Issue**: `Rate limit exceeded` (HIVA Chatbot)
- **Solution**: Wait for rate limit reset or increase `RATE_LIMIT_RPM`

**Issue**: `LLM not available`
- **Solution**: Check `GROQ_API_KEY` is set and valid

**Issue**: Slow responses
- **Solution**: Enable caching, reduce `RETRIEVAL_TOP_K`, or upgrade Groq tier

---

## 📝 License

[Your License]

---

## 🤝 Contributing

1. Follow existing code patterns
2. Add tests for new features
3. Update documentation
4. Ensure type hints throughout

---

Built with FastAPI, ChromaDB, and Groq. Designed for healthcare in Nigeria.
