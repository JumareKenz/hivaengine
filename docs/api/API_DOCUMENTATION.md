# HIVA Engine API Documentation

## Table of Contents

1. [Overview](#overview)
2. [Getting Started](#getting-started)
3. [Authentication](#authentication)
4. [API Endpoints](#api-endpoints)
5. [Data Models](#data-models)
6. [Error Handling](#error-handling)
7. [Rate Limiting](#rate-limiting)
8. [Client Examples](#client-examples)
9. [Deployment](#deployment)
10. [Appendix](#appendix)

---

## Overview

The **HIVA Engine API** provides a comprehensive interface for healthcare analytics and chatbot management. Built on FastAPI with OpenAPI 3.0 specification, it enables:

### Core Capabilities

| Feature | Description |
|---------|-------------|
| **Natural Language to SQL** | Convert plain English questions into SQL queries |
| **Multi-State Support** | Isolated data environments for Nigerian states (Osun, Zamfara, etc.) |
| **Chatbot Management** | Full lifecycle management for healthcare chatbots |
| **Document RAG** | Retrieval-augmented generation for policy documents |
| **Real-time Analytics** | Usage metrics and performance monitoring |

### Architecture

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
                              │   Nginx   │  ← SSL termination
                              └─────┬─────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────────┐
│                           API GATEWAY LAYER                                 │
│                    FastAPI Application (Port 8001)                          │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐│
│  │ Admin Chat  │  │   Agency    │  │  Chatbots   │  │      Health         ││
│  │   /admin    │  │  /agency    │  │ /chatbots   │  │    /health          ││
│  └─────────────┘  └─────────────┘  └─────────────┘  └─────────────────────┘│
└───────────────────────────────────┬────────────────────────────────────────┘
                                    │
          ┌─────────────────────────┼─────────────────────────┐
          │                         │                         │
    ┌─────▼─────┐           ┌───────▼────────┐      ┌────────▼────────┐
    │   Redis   │           │   PostgreSQL   │      │   Qdrant Vector │
    │   Cache   │           │   (Platform)   │      │     Store       │
    └───────────┘           └────────────────┘      └─────────────────┘
```

---

## Getting Started

### Base URLs

| Environment | URL |
|-------------|-----|
| Local Development | `http://localhost:8001` |
| Staging | `https://staging-api.hiva.chat` |
| Production | `https://api.hiva.chat` |

### Documentation URLs

After starting the API server, access the interactive documentation at:

| Interface | URL | Description |
|-----------|-----|-------------|
| Swagger UI | `/docs` | Interactive API explorer with "Try it out" feature |
| ReDoc | `/redoc` | Clean, responsive documentation |
| OpenAPI JSON | `/openapi.json` | Raw OpenAPI specification |

### Quick Start

```bash
# 1. Install dependencies
pip install fastapi uvicorn pyyaml pydantic

# 2. Start the server
python docs/api/main_swagger.py

# 3. Access documentation
open http://localhost:8001/docs
```

---

## Authentication

### JWT Bearer Authentication

All API endpoints (except health checks) require JWT Bearer authentication.

#### Obtaining a Token

**Admin Login:**
```http
POST /api/v1/admin/login
Content-Type: application/json

{
  "username": "admin",
  "password": "your_password"
}
```

**Response:**
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIs...",
  "token_type": "bearer",
  "expires_in": 3600
}
```

**Agency Login:**
```http
POST /api/v1/agency/auth/login
Content-Type: application/json

{
  "email": "admin@zamfara.gov.ng",
  "password": "your_password"
}
```

#### Using the Token

Include the token in the `Authorization` header:

```http
GET /api/v1/agency/connections
Authorization: Bearer eyJhbGciOiJSUzI1NiIs...
```

### Token Claims

| Claim | Description |
|-------|-------------|
| `sub` | User ID |
| `org_id` | Organization ID |
| `role` | User role (admin, analyst, viewer) |
| `exp` | Expiration timestamp |
| `iat` | Issued at timestamp |

---

## API Endpoints

### 1. Health & Monitoring

#### Root Endpoint
```http
GET /
```

Returns service information and configuration status.

**Response:**
```json
{
  "service": "Hiva Admin Chat API",
  "version": "2.1.0",
  "status": "running",
  "database_available": true,
  "vanna_ai_enabled": true,
  "state_isolation_enabled": true,
  "vault": "connected",
  "telegram_enabled": true,
  "documentation_urls": {
    "swagger_ui": "/docs",
    "redoc": "/redoc",
    "openapi_json": "/openapi.json"
  }
}
```

#### Kubernetes Probes

| Endpoint | Purpose | Success Response |
|----------|---------|------------------|
| `GET /health/live` | Liveness probe | `{"status": "alive"}` |
| `GET /health/ready` | Readiness probe | `{"status": "ready"}` |
| `GET /health/startup` | Startup probe | `{"status": "started"}` |

#### Prometheus Metrics
```http
GET /metrics
```

Returns Prometheus-compatible metrics for monitoring.

### 2. Admin Chat Endpoints

#### Natural Language Query
```http
POST /api/v1/admin/query
Authorization: Bearer <token>
Content-Type: application/json

{
  "query": "How many claims were submitted last month?",
  "session_id": "optional-session-id",
  "refine_query": false
}
```

**Response:**
```json
{
  "success": true,
  "data": [
    {"month": "2024-01", "claim_count": 1543, "total_amount": 45678000.50}
  ],
  "sql": "SELECT DATE_FORMAT(created_at, '%Y-%m') as month...",
  "sql_explanation": "This query counts claims grouped by month",
  "visualization": {
    "type": "bar_chart",
    "row_count": 1
  },
  "summary": "In January 2024, 1,543 claims were submitted...",
  "session_id": "session-id",
  "confidence": 0.95,
  "row_count": 1,
  "source": "vanna"
}
```

### 3. Agency Connections Endpoints

#### List Connections
```http
GET /api/v1/agency/connections
Authorization: Bearer <token>
```

#### Create Connection
```http
POST /api/v1/agency/connections
Authorization: Bearer <token>
Content-Type: application/json

{
  "display_name": "Production DB",
  "db_type": "mysql",
  "host": "db.zamfara.gov.ng",
  "port": 3306,
  "database_name": "health_analytics",
  "username": "readonly_user",
  "password": "secure_password",
  "ssl_mode": "require",
  "is_primary": true
}
```

#### Test Connection
```http
POST /api/v1/agency/connections/test
Authorization: Bearer <token>
Content-Type: application/json

{
  "db_type": "mysql",
  "host": "db.zamfara.gov.ng",
  "port": 3306,
  "database_name": "health_analytics",
  "username": "readonly_user",
  "password": "secure_password",
  "ssl_mode": "require"
}
```

**Response:**
```json
{
  "success": true,
  "latency_ms": 45,
  "message": "Connection successful",
  "server_version": "MySQL 8.0.35",
  "tables_count": 47
}
```

#### Get Schema
```http
GET /api/v1/agency/connections/{conn_id}/schema
Authorization: Bearer <token>
```

#### Refresh Schema
```http
POST /api/v1/agency/connections/{conn_id}/refresh-schema
Authorization: Bearer <token>
```

### 4. Agency Chat Endpoints

#### Natural Language Query
```http
POST /api/v1/agency/chat/query
Authorization: Bearer <token>
Content-Type: application/json

{
  "query": "How many claims were approved this month?",
  "connection_id": "conn-uuid",
  "session_id": "sess-uuid",
  "narrate": true
}
```

### 5. Agency Insights Endpoints

#### Generate Insight
```http
POST /api/v1/agency/insights/generate
Authorization: Bearer <token>
Content-Type: application/json

{
  "connection_id": "conn-uuid",
  "insight_type": "monthly_summary",
  "period": {
    "start": "2024-01-01",
    "end": "2024-01-31"
  },
  "format": "narrative"
}
```

**Insight Types:**
| Type | Description |
|------|-------------|
| `monthly_summary` | Claims volume and approval rate |
| `top_diagnoses` | Top 10 diagnosis codes |
| `claims_trend` | Month-over-month volume |
| `facility_performance` | Top facilities by approval rate |
| `anomaly_detection` | Claims above 3σ average |

### 6. Chatbot Management Endpoints

#### List Chatbots
```http
GET /api/v1/chatbots?page=1&page_size=20&status=active
Authorization: Bearer <token>
```

#### Create Chatbot
```http
POST /api/v1/chatbots
Authorization: Bearer <token>
Content-Type: application/json

{
  "name": "Zamfara Health Assistant",
  "system_prompt": "You are the Zamfara Health Assistant...",
  "welcome_message": "Sannu! Welcome to Zamfara Health Scheme.",
  "fallback_message": "I apologize, I don't have that information.",
  "brand_color": "#059669",
  "temperature": 0.7,
  "min_confidence": 0.8,
  "enable_citations": true,
  "domain_keywords": ["zamfara", "bhcpf", "health scheme"]
}
```

#### Chatbot State Transitions

```http
POST /api/v1/chatbots/{chatbot_id}/activate
POST /api/v1/chatbots/{chatbot_id}/pause
POST /api/v1/chatbots/{chatbot_id}/archive
```

**Valid Transitions:**
```
DRAFT → ACTIVE, ARCHIVED
ACTIVE → PAUSED, ARCHIVED
PAUSED → ACTIVE, ARCHIVED
ARCHIVED → (no transitions)
```

---

## Data Models

### Connection Model

```json
{
  "id": "uuid",
  "display_name": "string",
  "db_type": "mysql|postgresql|mssql",
  "host_masked": "string",
  "port": 3306,
  "database_name_masked": "string",
  "username_masked": "string",
  "password_set": true,
  "ssl_mode": "disable|require|verify-full",
  "is_primary": false,
  "status": "active|testing|error|revoked",
  "last_tested_at": "2024-01-15T10:00:00Z",
  "last_test_error": null,
  "schema_snapshot_at": "2024-01-15T10:00:00Z",
  "created_at": "2024-01-15T10:00:00Z",
  "updated_at": "2024-01-15T10:00:00Z"
}
```

### Chatbot Model

```json
{
  "id": "uuid",
  "organization_id": "uuid",
  "name": "string",
  "slug": "string",
  "status": "draft|active|paused|archived",
  "system_prompt": "string",
  "welcome_message": "string",
  "fallback_message": "string",
  "brand_color": "#059669",
  "temperature": 0.7,
  "top_k": 5,
  "min_confidence": 0.7,
  "enable_citations": true,
  "enable_grounding": true,
  "strict_domain": false,
  "created_at": "2024-01-15T10:00:00Z",
  "updated_at": "2024-01-15T10:00:00Z"
}
```

### Query Response Model

```json
{
  "success": true,
  "answer": "LLM narrative summary",
  "data": [{"key": "value"}],
  "sql_query": "SELECT ...",
  "visualization_type": "bar_chart|line_chart|stat_card|table|pie_chart",
  "execution_ms": 1250,
  "confidence": 0.92,
  "session_id": "uuid",
  "query_id": "uuid",
  "error": null,
  "row_count": 10
}
```

---

## Error Handling

### HTTP Status Codes

| Code | Meaning | Common Causes |
|------|---------|---------------|
| `200` | Success | Request completed successfully |
| `201` | Created | Resource created successfully |
| `204` | No Content | Resource deleted successfully |
| `400` | Bad Request | Invalid request body or parameters |
| `401` | Unauthorized | Missing or invalid JWT token |
| `403` | Forbidden | Insufficient permissions |
| `404` | Not Found | Resource doesn't exist |
| `409` | Conflict | Resource conflict (e.g., quota reached) |
| `422` | Unprocessable | Validation error |
| `429` | Rate Limited | Too many requests |
| `503` | Service Unavailable | Database or dependency unavailable |

### Error Response Format

```json
{
  "detail": "Error message description",
  "code": "ERROR_CODE",
  "timestamp": "2024-01-15T10:00:00Z"
}
```

### Validation Errors

```json
{
  "detail": [
    {
      "loc": ["body", "port"],
      "msg": "ensure this value is less than or equal to 65535",
      "type": "value_error.number.not_le"
    }
  ]
}
```

---

## Rate Limiting

### Limits

| Endpoint Type | Limit | Window |
|--------------|-------|--------|
| Agency Chat | 100 requests | 1 hour |
| Agency Insights | 50 requests | 1 hour |
| Admin Queries | 200 requests | 1 hour |
| Connection Tests | 10 requests | 1 hour |

### Rate Limit Headers

| Header | Description |
|--------|-------------|
| `X-RateLimit-Limit` | Maximum requests allowed |
| `X-RateLimit-Remaining` | Remaining requests in window |
| `X-RateLimit-Reset` | Seconds until limit resets |

### Rate Limit Response (429)

```json
{
  "detail": "Rate limit exceeded: 100 queries per hour. Retry after 2453s."
}
```

---

## Client Examples

### cURL Examples

See [examples_curl.md](examples_curl.md) for complete cURL examples.

### Python Examples

See [examples_python.py](examples_python.py) for Python client examples.

### JavaScript Examples

See [examples_javascript.js](examples_javascript.js) for JavaScript/Node.js examples.

---

## Deployment

### Docker Deployment

```dockerfile
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

EXPOSE 8001

CMD ["uvicorn", "docs.api.main_swagger:app", "--host", "0.0.0.0", "--port", "8001"]
```

### Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| `PLATFORM_DB_URL` | PostgreSQL connection string | Yes |
| `MASTER_ENCRYPTION_KEY` | AES-256 encryption key (base64) | Yes |
| `GROQ_API_KEY` | LLM API key | Yes |
| `REDIS_URL` | Redis cache URL | No |
| `JWT_SECRET_KEY` | JWT signing key | Yes |
| `VAULT_ENABLED` | Enable HashiCorp Vault | No |
| `TELEGRAM_BOT_TOKEN` | Alert notifications | No |

### Kubernetes Deployment

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hiva-api
spec:
  replicas: 3
  selector:
    matchLabels:
      app: hiva-api
  template:
    metadata:
      labels:
        app: hiva-api
    spec:
      containers:
      - name: api
        image: hiva/engine:latest
        ports:
        - containerPort: 8001
        env:
        - name: PLATFORM_DB_URL
          valueFrom:
            secretKeyRef:
              name: hiva-secrets
              key: db-url
        livenessProbe:
          httpGet:
            path: /health/live
            port: 8001
          initialDelaySeconds: 10
          periodSeconds: 10
        readinessProbe:
          httpGet:
            path: /health/ready
            port: 8001
          initialDelaySeconds: 5
          periodSeconds: 5
```

---

## Appendix

### State Codes

| Code | State |
|------|-------|
| `OS` | Osun |
| `ZA` | Zamfara |
| `IM` | Imo |
| `KE` | Kebbi |
| `KO` | Kogi |
| `KA` | Kaduna |
| `FC` | FCT (Abuja) |
| `AD` | Adamawa |
| `SO` | Sokoto |

### Database Types

| Type | Description |
|------|-------------|
| `mysql` | MySQL 8.0+ |
| `postgresql` | PostgreSQL 14+ |
| `mssql` | Microsoft SQL Server |

### SSL Modes

| Mode | Description |
|------|-------------|
| `disable` | No SSL (development only) |
| `require` | SSL required but no cert verification |
| `verify-full` | SSL with full certificate verification |

### Changelog

| Version | Date | Changes |
|---------|------|---------|
| 2.1.0 | 2024-03-01 | Added agency insights, enhanced rate limiting |
| 2.0.0 | 2024-02-01 | Multi-state support, JWT authentication |
| 1.0.0 | 2024-01-01 | Initial release |

---

## Support

For support and questions:

- Email: support@hiva.chat
- Documentation: https://docs.hiva.chat
- API Status: https://status.hiva.chat

---

<p align="center">
  <sub>Built with ❤️ for Healthcare Analytics in Nigeria</sub>
</p>
