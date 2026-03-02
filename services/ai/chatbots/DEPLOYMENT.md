# Deployment Guide - HIVA Chatbots

Complete deployment instructions for production environments.

---

## 📋 Table of Contents

1. [Prerequisites](#prerequisites)
2. [Local Development](#local-development)
3. [Docker Deployment](#docker-deployment)
4. [Production Deployment](#production-deployment)
5. [Configuration](#configuration)
6. [Monitoring](#monitoring)
7. [Troubleshooting](#troubleshooting)

---

## Prerequisites

### System Requirements

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| CPU | 2 cores | 4+ cores |
| RAM | 4 GB | 8 GB |
| Disk | 10 GB | 50 GB SSD |
| Network | 100 Mbps | 1 Gbps |

### Software Requirements

- Python 3.10+
- Docker 20.10+ (for containerized deployment)
- Docker Compose 2.0+ (for orchestrated deployment)
- Git

### API Keys

- **Groq API Key**: Required for both chatbots
  - Get from: https://console.groq.com
  - Recommended model: `llama-3.1-8b-instant`

---

## Local Development

### 1. Clone and Setup

```bash
# Navigate to the AI services directory
cd services/ai

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
pip install rank-bm25  # Additional for Provider Chatbot
```

### 2. Environment Configuration

Create `.env` file in `services/ai/`:

```env
# ============================================
# GROQ API (Required for both)
# ============================================
GROQ_API_KEY=gsk_your_groq_api_key_here

# ============================================
# HIVA Public Chatbot Settings
# ============================================
HIVA_PUBLIC_PORT=8004
HIVA_PUBLIC_LOG_LEVEL=INFO
HIVA_PUBLIC_RATE_LIMIT_RPM=10

# ============================================
# Provider Chatbot Settings
# ============================================
PROVIDER_CHATBOT_PORT=8005
PROVIDER_API_KEY=your_secure_provider_key_here
REQUIRE_API_KEY=true

# RAG Configuration
RETRIEVAL_TOP_K=5
MIN_SIMILARITY_THRESHOLD=0.6
CHUNK_SIZE=500
```

### 3. Run HIVA Public Chatbot

```bash
cd chatbots/hiva_chatbot
uvicorn main:app --host 0.0.0.0 --port 8002 --reload
```

Test:
```bash
curl http://localhost:8004/health
curl -X POST http://localhost:8004/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "What is health insurance?"}'
```

### 4. Run Provider Chatbot

```bash
cd chatbots/provider_chatbot
uvicorn main:app --host 0.0.0.0 --port 8003 --reload
```

Test:
```bash
curl http://localhost:8005/health

# First, ingest documents
curl -X POST http://localhost:8005/api/v1/ingest \
  -H "Authorization: Bearer your_secure_provider_key_here" \
  -H "Content-Type: application/json" \
  -d '{"clear_existing": false}'

# Then chat
curl -X POST http://localhost:8005/api/v1/chat \
  -H "Authorization: Bearer your_secure_provider_key_here" \
  -H "Content-Type: application/json" \
  -d '{"message": "How do I submit a claim?"}'
```

---

## Docker Deployment

### 1. Build Images

```bash
cd services/ai

# Build HIVA Public Chatbot
docker build -t hiva-public-chatbot:latest \
  -f chatbots/hiva_chatbot/Dockerfile .

# Build Provider Chatbot
docker build -t provider-chatbot:latest \
  -f chatbots/provider_chatbot/Dockerfile .
```

### 2. Run Containers

```bash
# HIVA Public Chatbot
docker run -d \
  --name hiva-public-chatbot \
  -p 8004:8004 \
  -e GROQ_API_KEY=$GROQ_API_KEY \
  -e LOG_LEVEL=INFO \
  --restart unless-stopped \
  hiva-public-chatbot:latest

# Provider Chatbot
docker run -d \
  --name provider-chatbot \
  -p 8005:8005 \
  -e GROQ_API_KEY=$GROQ_API_KEY \
  -e PROVIDER_API_KEY=$PROVIDER_API_KEY \
  -e REQUIRE_API_KEY=true \
  -v $(pwd)/provider_docs:/app/knowledge_base:ro \
  -v provider-vector-store:/app/vector_store \
  --restart unless-stopped \
  provider-chatbot:latest
```

### 3. Docker Compose (Recommended)

```bash
cd services/ai/chatbots

# Create environment file
cp .env.example .env
# Edit .env with your values

# Start services
docker-compose up -d

# View logs
docker-compose logs -f

# Stop services
docker-compose down

# Stop and remove volumes
docker-compose down -v
```

---

## Production Deployment

### Cloud Deployment Options

#### Option 1: AWS ECS/Fargate

```bash
# Create ECR repositories
aws ecr create-repository --repository-name hiva-public-chatbot
aws ecr create-repository --repository-name provider-chatbot

# Build and push images
aws ecr get-login-password | docker login --username AWS --password-stdin $AWS_ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com

docker tag hiva-public-chatbot:latest $AWS_ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/hiva-public-chatbot:latest
docker push $AWS_ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/hiva-public-chatbot:latest
```

#### Option 2: Google Cloud Run

```bash
# Build and push to GCR
gcloud builds submit --tag gcr.io/$PROJECT_ID/hiva-public-chatbot

# Deploy
gcloud run deploy hiva-public-chatbot \
  --image gcr.io/$PROJECT_ID/hiva-public-chatbot \
  --platform managed \
  --region us-central1 \
  --port 8002 \
  --set-env-vars GROQ_API_KEY=$GROQ_API_KEY
```

#### Option 3: Azure Container Instances

```bash
# Create resource group
az group create --name hiva-chatbots --location eastus

# Deploy HIVA Public Chatbot
az container create \
  --resource-group hiva-chatbots \
  --name hiva-public-chatbot \
  --image hiva-public-chatbot:latest \
  --ports 8002 \
  --environment-variables GROQ_API_KEY=$GROQ_API_KEY
```

### Production Checklist

- [ ] Use strong, unique API keys
- [ ] Enable HTTPS/TLS termination
- [ ] Configure proper CORS origins
- [ ] Set up monitoring and alerting
- [ ] Enable request logging
- [ ] Configure backup for Provider Chatbot KB
- [ ] Set up rate limiting at load balancer level
- [ ] Use secrets management (AWS Secrets Manager, etc.)
- [ ] Configure health check endpoints in load balancer
- [ ] Set up auto-scaling based on CPU/memory

---

## Configuration

### HIVA Public Chatbot

| Variable | Default | Description |
|----------|---------|-------------|
| `GROQ_API_KEY` | - | **Required** Groq API key |
| `PORT` | 8002 | Service port |
| `HOST` | 0.0.0.0 | Bind address |
| `LOG_LEVEL` | INFO | DEBUG, INFO, WARNING, ERROR |
| `RATE_LIMIT_RPM` | 10 | Requests per minute per IP |
| `RATE_LIMIT_BURST` | 3 | Burst allowance |
| `MAX_QUERY_LENGTH` | 500 | Max characters per query |
| `BLOCK_EMERGENCY_QUERIES` | true | Detect emergency keywords |
| `ENABLE_MEDLINE_PLUS` | true | Use MedlinePlus API |
| `ENABLE_HEALTH_GOV` | true | Use Health.gov API |

### Provider Chatbot

| Variable | Default | Description |
|----------|---------|-------------|
| `GROQ_API_KEY` | - | **Required** Groq API key |
| `PROVIDER_API_KEY` | - | API key for authentication |
| `REQUIRE_API_KEY` | true | Enforce authentication |
| `PORT` | 8003 | Service port |
| `KNOWLEDGE_BASE_PATH` | app/rag/faqs/providers | Document directory |
| `VECTOR_STORE_PATH` | app/rag/db/... | ChromaDB storage |
| `COLLECTION_NAME` | provider_claimify_kb | Collection name |
| `RETRIEVAL_TOP_K` | 5 | Documents to retrieve |
| `MIN_SIMILARITY_THRESHOLD` | 0.6 | Min relevance score (0-1) |
| `CHUNK_SIZE` | 500 | Document chunk size |
| `STRICT_RETRIEVAL` | true | Refuse if no good match |
| `REQUIRE_CITATIONS` | true | Include source citations |

---

## Monitoring

### Health Checks

Both services expose health endpoints:

```bash
# Simple health check
curl http://localhost:8004/health
curl http://localhost:8005/health

# Detailed health check
curl http://localhost:8004/api/v1/health
curl http://localhost:8005/api/v1/health
```

### Metrics in Responses

Every response includes performance metrics:

```json
{
  "processing_time_ms": 850,
  "confidence_score": 0.92,
  "tokens_used": 245
}
```

### Logging

Structured logs are written to stdout:

```bash
# View logs
docker logs -f hiva-public-chatbot
docker logs -f provider-chatbot

# JSON log format for production
{"timestamp": "2024-01-15T10:30:00Z", "level": "INFO", "message": "..."}
```

### Prometheus Metrics (Optional)

Add Prometheus middleware for metrics collection:

```python
from prometheus_client import make_asgi_app

metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)
```

---

## Troubleshooting

### Issue: Services won't start

**Symptoms**: Container exits immediately

**Solutions**:
1. Check logs: `docker logs hiva-public-chatbot`
2. Verify GROQ_API_KEY is set
3. Check port availability: `netstat -tlnp | grep 8004`

### Issue: Provider Chatbot returns "No documents"

**Symptoms**: All responses are refusals

**Solutions**:
1. Check KB status: `curl http://localhost:8005/api/v1/knowledge-base/status`
2. Run ingestion: `POST /api/v1/ingest`
3. Verify document path is mounted correctly

### Issue: Slow responses

**Symptoms**: Response time > 3 seconds

**Solutions**:
1. Check Groq API status: https://status.groq.com
2. Reduce `RETRIEVAL_TOP_K` to 3
3. Enable caching
4. Check network latency to Groq API

### Issue: Rate limit exceeded

**Symptoms**: HTTP 429 errors

**Solutions**:
1. Check rate limit headers in response
2. Implement client-side backoff
3. Increase `RATE_LIMIT_RPM` (if appropriate)

### Issue: Out of memory

**Symptoms**: Container killed by OOM

**Solutions**:
1. Increase container memory limit
2. Reduce `MAX_CONVERSATION_HISTORY`
3. Limit concurrent requests

---

## Security Best Practices

1. **Never commit API keys** - Use environment variables or secrets manager
2. **Use HTTPS** - Always terminate TLS at load balancer
3. **Validate inputs** - Both services have Pydantic validation
4. **Rate limiting** - Configured at service and load balancer level
5. **CORS** - Restrict to known origins only
6. **Audit logging** - Enable for compliance
7. **Regular updates** - Keep dependencies updated

---

## Support

For issues and questions:
- Check logs first
- Review this deployment guide
- Consult the main README.md
- Create an issue in the repository

---

**Version**: 1.0.0  
**Last Updated**: 2024  
**Maintainer**: HIVA AI Team
