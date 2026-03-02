# HIVA Engine

<p align="center">
  <strong>Healthcare Intelligence & Analytics Platform</strong><br>
  <em>AI-Powered Natural Language Analytics for Health Insurance and Medical Data</em>
</p>

<p align="center">
  <a href="#features">Features</a> •
  <a href="#architecture">Architecture</a> •
  <a href="#quick-start">Quick Start</a> •
  <a href="#api-reference">API</a> •
  <a href="#deployment">Deployment</a> •
  <a href="#contributing">Contributing</a>
</p>

---

## 🌟 Overview

HIVA Engine is a production-grade healthcare analytics platform that enables natural language querying of health insurance databases. It combines modern AI/ML techniques with robust security, multi-tenancy, and enterprise-grade compliance features.

### Key Capabilities

- **Natural Language to SQL**: Ask questions in plain English, get structured data answers
- **Multi-State Support**: Isolated data environments for different Nigerian states (Osun, Zamfara, etc.)
- **Enterprise Security**: End-to-end encryption, PII redaction, audit logging, NDPR/NITDA compliant
- **Vector RAG**: Document retrieval augmented generation for policy and clinical documents
- **Real-time Analytics**: Connection health monitoring, Prometheus metrics, Telegram alerting

---

## ✨ Features

### Core Platform

| Feature | Description | Status |
|---------|-------------|--------|
| **NL-to-SQL Pipeline** | AI-powered natural language to SQL translation | ✅ Production |
| **Multi-Tenant Architecture** | Org-based isolation with encrypted credentials | ✅ Production |
| **Schema Discovery** | Automatic database introspection and caching | ✅ Production |
| **Intent Classification** | Smart table filtering for large schemas | ✅ Production |
| **Rate Limiting** | Tier-based limits (Free/Standard/Enterprise) | ✅ Production |

### Security & Compliance

| Feature | Description | Status |
|---------|-------------|--------|
| **AES-256-GCM Encryption** | Field-level encryption for all credentials | ✅ Production |
| **PII Redaction** | Automatic detection and masking of sensitive data | ✅ Production |
| **Audit Logging** | Immutable query audit trail with hash chaining | ✅ Production |
| **3-Layer Read-Only** | Session-level + SQL sanitizer + query limits | ✅ Production |
| **NDPR/NITDA Compliant** | Nigerian data protection regulations | ✅ Production |

### Monitoring & Observability

| Feature | Description | Status |
|---------|-------------|--------|
| **Prometheus Metrics** | 6 key metrics exposed on `/metrics` | ✅ Production |
| **Health Monitoring** | Automated connection testing every 4 hours | ✅ Production |
| **Telegram Alerts** | Real-time failure notifications | ✅ Production |
| **Circuit Breakers** | Automatic degradation on LLM failures | ✅ Production |

---

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              CLIENT LAYER                                    │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐ │
│  │   Web UI    │  │ Mobile App  │  │   Widget    │  │    Admin Dashboard   │ │
│  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘  └──────────┬──────────┘ │
└─────────┼────────────────┼────────────────┼────────────────────┼────────────┘
          │                │                │                    │
          └────────────────┴────────────────┴────────────────────┘
                                    │
                              ┌─────▼─────┐
                              │   Nginx   │  ← SSL termination, rate limiting
                              └─────┬─────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────────┐
│                           API GATEWAY LAYER                                 │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │                    FastAPI Application (Port 8001)                   │   │
│  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐ │   │
│  │  │ /api/v1/    │  │ /api/v1/    │  │ /api/v1/    │  │   Health    │ │   │
│  │  │   admin     │  │   agency    │  │    chat     │  │   /metrics  │ │   │
│  │  └─────────────┘  └─────────────┘  └─────────────┘  └─────────────┘ │   │
│  └─────────────────────────────────────────────────────────────────────┘   │
└───────────────────────────────────┬────────────────────────────────────────┘
                                    │
          ┌─────────────────────────┼─────────────────────────┐
          │                         │                         │
    ┌─────▼─────┐           ┌───────▼────────┐      ┌────────▼────────┐
    │   Redis   │           │   PostgreSQL   │      │   Qdrant Vector │
    │   Cache   │           │   (Platform)   │      │     Store       │
    └───────────┘           └────────────────┘      └─────────────────┘
                                    │
                    ┌───────────────┴───────────────┐
                    │                               │
            ┌───────▼────────┐            ┌────────▼────────┐
            │  MySQL/Postgre │            │  MySQL/Postgre  │
            │  (State DBs)   │            │  (HIP Analytics)│
            └────────────────┘            └─────────────────┘
```

---

## 🚀 Quick Start

### Prerequisites

- Docker & Docker Compose
- Python 3.12+ (for local development)
- PostgreSQL 15+ (for platform metadata)
- Redis 7+ (for caching and rate limiting)

### 1. Clone Repository

```bash
git clone https://github.com/JumareKenz/hivaengine.git
cd hivaengine
```

### 2. Environment Setup

```bash
# Copy template
cp services/ai/admin_chat/.env.template services/ai/admin_chat/.env

# Edit with your credentials
nano services/ai/admin_chat/.env
```

Required environment variables:
```bash
# Database
PLATFORM_DB_URL=postgresql://hiva:hiva_secret@localhost:5432/hiva_db
MASTER_ENCRYPTION_KEY=<base64-encoded-32-byte-key>

# APIs
GROQ_API_KEY=gsk_xxxxxxxxxxxxxxxxxxxxxxxx

# Optional but recommended
REDIS_URL=redis://localhost:6379/0
TELEGRAM_BOT_TOKEN=<for-alerts>
```

### 3. Database Setup

```bash
cd services/ai/admin_chat

# Run migrations
PLATFORM_DB_URL="postgresql://hiva:hiva_secret@localhost:5432/hiva_db" \
  alembic upgrade head

# (Optional) Migrate legacy state connections
python scripts/migrate_legacy_states_to_connections.py --dry-run
python scripts/migrate_legacy_states_to_connections.py
```

### 4. Start Services

```bash
# Using Docker Compose
docker-compose -f services/ai/admin_chat/docker-compose.yml up -d

# Or run locally
python services/ai/admin_chat/main.py
```

### 5. Verify Installation

```bash
# Health check
curl http://localhost:8001/health

# Run tests
cd services/ai/admin_chat
pytest tests/agency/ -v
```

---

## 📚 API Reference

### Authentication

All endpoints require JWT authentication:

```bash
curl -X POST http://localhost:8001/api/v1/admin/login \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "***"}'
```

### Core Endpoints

#### Natural Language Query
```bash
POST /api/v1/agency/chat/query
Authorization: Bearer <token>
Content-Type: application/json

{
  "query": "How many claims were submitted last month?",
  "connection_id": "conn-uuid",
  "session_id": "optional-session-id",
  "narrate": true
}
```

#### Generate Insights
```bash
POST /api/v1/agency/insights/generate
Authorization: Bearer <token>

{
  "insight_type": "monthly_summary",
  "connection_id": "conn-uuid",
  "period": "current_month"
}
```

#### Manage Connections
```bash
# List connections
GET /api/v1/agency/connections

# Create connection
POST /api/v1/agency/connections
{
  "display_name": "Production DB",
  "db_type": "mysql",
  "host": "db.example.com",
  "port": 3306,
  "database_name": "analytics",
  "username": "readonly",
  "password": "secret"
}
```

### Metrics

```bash
# Prometheus metrics
curl http://localhost:8001/metrics

# Health probes
curl http://localhost:8001/health/live    # Liveness
curl http://localhost:8001/health/ready   # Readiness
curl http://localhost:8001/health/startup # Startup
```

---

## 🏢 Deployment

### Production Checklist

- [ ] Use proper secrets management (Vault or environment)
- [ ] Enable SSL/TLS with valid certificates
- [ ] Configure Redis for session caching
- [ ] Set up PostgreSQL with backups
- [ ] Enable Telegram alerts for failures
- [ ] Configure Prometheus scraping
- [ ] Review rate limits for your tier
- [ ] Run database migrations

### Customer VPC / On-Premise

See [Sidecar Deployment Guide](services/ai/admin_chat/docs/deployment/sidecar_vpc_onprem.md) for:
- Architecture diagrams
- PrivateLink/VPN setup
- Docker Compose configuration
- Compliance notes (NDPR, NITDA)

### Docker Compose Example

```yaml
version: "3.9"
services:
  hiva-admin:
    image: ghcr.io/jumarekenz/hivaengine:latest
    ports:
      - "8001:8001"
    environment:
      - PLATFORM_DB_URL=${PLATFORM_DB_URL}
      - MASTER_ENCRYPTION_KEY=${MASTER_ENCRYPTION_KEY}
      - GROQ_API_KEY=${GROQ_API_KEY}
    depends_on:
      - postgres
      - redis

  postgres:
    image: pgvector/pgvector:pg15
    environment:
      POSTGRES_DB: hiva_platform
      POSTGRES_USER: hiva
      POSTGRES_PASSWORD: ${DB_PASSWORD}
    volumes:
      - postgres_data:/var/lib/postgresql/data

  redis:
    image: redis:7-alpine
    command: redis-server --maxmemory 256mb --maxmemory-policy allkeys-lru

volumes:
  postgres_data:
```

---

## 🧪 Testing

### Run Test Suite

```bash
cd services/ai/admin_chat

# All tests
pytest tests/ -v

# Agency-specific tests (224 tests)
pytest tests/agency/ -v

# With coverage
pytest tests/agency/ --cov=app --cov-report=html
```

### Test Categories

| Test File | Count | Description |
|-----------|-------|-------------|
| `test_intent_classification.py` | 26 | Query intent classification |
| `test_org_rate_limits.py` | 27 | Rate limiting and tier logic |
| `test_health_monitor.py` | 28 | Connection health monitoring |
| `test_prometheus_metrics.py` | 24 | Metrics collection |
| `test_vector_db_stubs.py` | 20 | Vector database scaffolding |
| `test_chat_pipeline.py` | 17 | End-to-end NL-to-SQL |
| `test_connections_api.py` | 23 | Connection management |

---

## 🔒 Security

### Encryption

- **At Rest**: AES-256-GCM for credential fields
- **In Transit**: TLS 1.2+ for all connections
- **Key Management**: HKDF-SHA256 or HashiCorp Vault

### Compliance

| Requirement | Implementation |
|-------------|----------------|
| NDPR Art. 2.1 | Explicit consent via credential provision |
| NDPR Art. 2.6 | SELECT-only queries, 1000 row limit |
| NITDA CIIP | AES-256-GCM encryption, TLS transit |
| 7-Year Audit | Append-only audit log with hash chaining |
| 72h Breach Notice | Telegram alerts on health failures |

---

## 📊 Monitoring

### Prometheus Metrics

```prometheus
# Query latency
hiva_chat_query_latency_seconds{org_id="...", success="true"}

# Token usage
hiva_llm_tokens_used_total{org_id="...", model="..."}

# Connection health
hiva_connections_tested_total{status="success"}

# Rate limiting
hiva_rate_limit_hits_total{org_id="...", endpoint="chat"}
```

### Alerting

Configure Telegram alerts for:
- Connection health failures (3+ consecutive)
- Rate limit threshold breaches
- LLM API circuit breaker trips

---

## 🤝 Contributing

### Development Setup

```bash
# Install dependencies
pip install -r services/ai/admin_chat/requirements.txt

# Install dev dependencies
pip install pytest pytest-asyncio black isort mypy

# Run linting
black services/ai/admin_chat/app
isort services/ai/admin_chat/app
mypy services/ai/admin_chat/app
```

### Commit Guidelines

- Use conventional commits: `feat:`, `fix:`, `docs:`, `test:`
- Write tests for new features
- Update documentation for API changes
- Ensure all tests pass before PR

---

## 📄 License

This project is proprietary and confidential. Unauthorized copying, distribution, or use is strictly prohibited.

---

## 🙏 Acknowledgments

- Built with [FastAPI](https://fastapi.tiangolo.com/)
- AI powered by [Groq](https://groq.com/)
- Vector search by [Qdrant](https://qdrant.tech/)

---

<p align="center">
  <sub>Built with ❤️ for Healthcare Analytics in Nigeria</sub>
</p>
