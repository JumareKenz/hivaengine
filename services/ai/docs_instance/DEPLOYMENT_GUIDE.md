# HIVA Engine - Documentation Instance Deployment Guide

Complete deployment instructions for hosting API documentation at `https://docs.hiva.chat` while keeping production at `https://api.hiva.chat` clean.

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Code Changes](#1-code-changes)
4. [Environment Variables](#2-environment-variables)
5. [Docker Deployment](#3-docker-deployment)
6. [Nginx Configuration](#4-nginx-configuration)
7. [Cloudflare DNS](#5-cloudflare-dns)
8. [Deployment Steps](#6-deployment--verification)
9. [Security Best Practices](#7-security--best-practices)
10. [Troubleshooting](#8-edge-cases--troubleshooting)

---

## Overview

### Goal
- **Production** (`api.hiva.chat`): Clean API, no documentation endpoints (404 on `/docs`)
- **Documentation** (`docs.hiva.chat`): Full interactive Swagger/ReDoc with working "Try it out"

### Key Design Decisions

| Aspect | Production | Documentation |
|--------|-----------|---------------|
| Docs Enabled | `false` | `true` |
| Port | 8001 | 8002 |
| DB Access | Full read/write | Read-only (recommended) |
| Rate Limits | Normal | Stricter |
| SSL | Cloudflare → Nginx | Cloudflare → Nginx |

---

## Architecture

```
                            Cloudflare
                                │
           ┌────────────────────┼────────────────────┐
           │                    │                    │
           ▼                    ▼                    ▼
   ┌──────────────┐    ┌──────────────┐    ┌──────────────┐
   │ api.hiva.chat│    │docs.hiva.chat│    │hiva.chat     │
   │  (orange ⛅) │    │  (orange ⛅) │    │  (website)   │
   └──────┬───────┘    └──────┬───────┘    └──────────────┘
          │                   │
          ▼                   ▼
   ┌──────────────┐    ┌──────────────┐
   │   Nginx      │    │   Nginx      │
   │  (port 443)  │    │  (port 443)  │
   │              │    │              │
   │ proxy_pass   │    │ proxy_pass   │
   │   :8001      │    │   :8002      │
   └──────┬───────┘    └──────┬───────┘
          │                   │
          ▼                   ▼
   ┌──────────────┐    ┌──────────────┐
   │  Production  │    │    Docs      │
   │   Instance   │    │   Instance   │
   │   :8001      │    │   :8002      │
   │              │    │              │
   │ docs_url=None│    │ docs_url=    │
   │ redoc_url=None    │    "/docs"   │
   │              │    │ redoc_url=   │
   │              │    │    "/redoc"  │
   └──────────────┘    └──────────────┘
```

---

## 1. Code Changes

### Modified FastAPI App Initialization

File: `services/ai/admin_chat/main.py` (or your app's main file)

```python
import os
from fastapi import FastAPI

# Environment-based configuration
ENABLE_API_DOCS = os.getenv("ENABLE_API_DOCS", "false").lower() == "true"
API_ROOT_PATH = os.getenv("API_ROOT_PATH", "/api/v1")

# Conditional documentation URLs - KEY CHANGE
# When docs are disabled, these are None → returns 404
docs_url = "/docs" if ENABLE_API_DOCS else None
redoc_url = "/redoc" if ENABLE_API_DOCS else None
openapi_url = "/openapi.json" if ENABLE_API_DOCS else None

# Create FastAPI app with conditional docs
app = FastAPI(
    title="HIVA Engine API",
    description="Healthcare Intelligence & Analytics Platform",
    version="2.1.0",
    docs_url=docs_url,      # None when disabled
    redoc_url=redoc_url,    # None when disabled
    openapi_url=openapi_url,  # None when disabled
    root_path=API_ROOT_PATH if not ENABLE_API_DOCS else "",
)
```

### Key Points

1. **`docs_url=None`**: When `None`, FastAPI doesn't mount the `/docs` endpoint → returns 404
2. **`root_path`**: Important for correct URL generation in Swagger "Try it out"
3. **Same codebase**: Both instances use identical code, only env vars differ

---

## 2. Environment Variables

### Production Instance (`api.hiva.chat`)

```bash
# /opt/hiva/services/ai/admin_chat/.env

# CRITICAL: Docs disabled
ENABLE_API_DOCS=false
API_ROOT_PATH=/api/v1

PORT=8001
HOST=0.0.0.0
UVICORN_WORKERS=4

# Production database
PLATFORM_DB_URL=postgresql://hiva:hiva_secret@localhost:5432/hiva_db
REDIS_URL=redis://localhost:6379/0

# Rate limiting
RATE_LIMIT_PER_MINUTE=100
```

### Documentation Instance (`docs.hiva.chat`)

```bash
# /opt/hiva/services/ai/docs_instance/.env

# CRITICAL: Docs enabled
ENABLE_API_DOCS=true
API_ROOT_PATH=

PORT=8002
HOST=0.0.0.0
UVICORN_WORKERS=2

# Read-only database access (security best practice)
PLATFORM_DB_URL=postgresql://hiva_readonly:password@localhost:5432/hiva_db
REDIS_URL=redis://localhost:6379/1

# Stricter rate limiting
RATE_LIMIT_PER_MINUTE=60
```

### Environment Variable Comparison

| Variable | Production | Docs Instance | Notes |
|----------|-----------|---------------|-------|
| `ENABLE_API_DOCS` | `false` | `true` | **Critical difference** |
| `API_ROOT_PATH` | `/api/v1` | (empty) | For correct Swagger URLs |
| `PORT` | `8001` | `8002` | Avoid conflict |
| `UVICORN_WORKERS` | `4` | `2` | Fewer resources for docs |
| `DB_USER` | `hiva` | `hiva_readonly` | Security isolation |
| `REDIS_DB` | `0` | `1` | Key isolation |
| `RATE_LIMIT` | `100/min` | `60/min` | Stricter for docs |

---

## 3. Docker Deployment

### Option A: Docker Compose (Recommended)

File: `services/ai/docs_instance/docker-compose.docs.yml`

```yaml
version: "3.9"

services:
  hiva-docs:
    build:
      context: ../admin_chat  # Same as production
      dockerfile: Dockerfile
    container_name: hiva-docs-instance
    
    ports:
      - "127.0.0.1:8002:8002"  # Different port
    
    environment:
      - ENABLE_API_DOCS=true          # Enable docs
      - PORT=8002
      - API_ROOT_PATH=                # Empty
      - UVICORN_WORKERS=2
      - PLATFORM_DB_URL=postgresql://hiva_readonly:password@db:5432/hiva_db
      - REDIS_URL=redis://redis:6379/1
      - ALLOWED_ORIGINS=https://docs.hiva.chat
    
    volumes:
      - ../keys:/app/keys:ro
    
    networks:
      - hiva-network
    
    restart: unless-stopped

networks:
  hiva-network:
    external: true
```

Deploy:
```bash
cd /opt/hiva/services/ai/docs_instance
docker-compose -f docker-compose.docs.yml up -d
```

### Option B: Single Container (Quick Test)

```bash
# Production (no docs)
docker run -d \
  --name hiva-prod \
  -p 127.0.0.1:8001:8001 \
  -e ENABLE_API_DOCS=false \
  -e API_ROOT_PATH=/api/v1 \
  -e PORT=8001 \
  hiva/engine:latest

# Documentation (with docs)
docker run -d \
  --name hiva-docs \
  -p 127.0.0.1:8002:8002 \
  -e ENABLE_API_DOCS=true \
  -e API_ROOT_PATH= \
  -e PORT=8002 \
  hiva/engine:latest
```

---

## 4. Nginx Configuration

### Step 1: Create Nginx Config

File: `/etc/nginx/sites-available/docs.hiva.chat.conf`

```nginx
# Upstream for docs backend
upstream hiva_docs_backend {
    server 127.0.0.1:8002;
    keepalive 32;
}

# HTTP → HTTPS redirect
server {
    listen 80;
    server_name docs.hiva.chat;
    
    location /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }
    
    location / {
        return 301 https://$server_name$request_uri;
    }
}

# HTTPS server
server {
    listen 443 ssl http2;
    server_name docs.hiva.chat;
    
    # SSL certificates
    ssl_certificate /etc/letsencrypt/live/hiva.chat/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/hiva.chat/privkey.pem;
    
    # Modern SSL
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384;
    ssl_prefer_server_ciphers off;
    
    # Proxy to docs backend
    location / {
        proxy_pass http://hiva_docs_backend;
        
        # Critical headers for FastAPI
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Forwarded-Port $server_port;
        
        # Timeouts
        proxy_connect_timeout 60s;
        proxy_send_timeout 60s;
        proxy_read_timeout 60s;
    }
    
    # Rate limiting
    limit_req_zone $binary_remote_addr zone=docs_limit:10m rate=10r/s;
    limit_req zone=docs_limit burst=20 nodelay;
}
```

### Step 2: Enable Site

```bash
# Create symlink
sudo ln -s /etc/nginx/sites-available/docs.hiva.chat.conf \
  /etc/nginx/sites-enabled/

# Test config
sudo nginx -t

# Reload nginx
sudo systemctl reload nginx
```

---

## 5. Cloudflare DNS

### Step 1: Add DNS Record

1. Login to Cloudflare dashboard
2. Select domain: `hiva.chat`
3. Go to **DNS** → **Records**
4. Click **Add Record**

| Field | Value |
|-------|-------|
| Type | `A` |
| Name | `docs` |
| IPv4 address | `<your-server-ip>` |
| Proxy status | **Proxied** (orange cloud) |
| TTL | Auto |

### Step 2: SSL/TLS Settings

1. Go to **SSL/TLS** → **Overview**
2. Set encryption mode to: **Full (strict)**
3. Enable **Always Use HTTPS**
4. Under **Edge Certificates**: ensure `*.hiva.chat` is covered

### Step 3: Page Rules (Optional)

Add page rule for security headers:

```
URL: docs.hiva.chat/*
Settings:
  - Always Use HTTPS: ON
  - Security Level: High
  - Browser Cache TTL: 5 minutes
```

---

## 6. Deployment & Verification

### Step-by-Step Deployment

```bash
# 1. Navigate to docs instance directory
cd /opt/hiva/services/ai/docs_instance

# 2. Create environment file
cp .env.example .env
nano .env  # Edit with your values

# 3. Start docs container
docker-compose -f docker-compose.docs.yml up -d

# 4. Check container is running
docker ps | grep hiva-docs

# 5. Verify health locally
curl http://127.0.0.1:8002/api/v1/health

# 6. Deploy nginx config
sudo cp nginx/docs.hiva.chat.conf /etc/nginx/sites-available/
sudo ln -sf /etc/nginx/sites-available/docs.hiva.chat.conf \
  /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx

# 7. Verify SSL certificate exists
sudo certbot certificates | grep hiva.chat

# 8. Test from server
curl -H "Host: docs.hiva.chat" https://127.0.0.1/health \
  --cacert /etc/letsencrypt/live/hiva.chat/fullchain.pem
```

### Verification Checklist

```bash
#!/bin/bash
# save as: verify_docs_deployment.sh

echo "=== Verification Script ==="

# 1. Check docs.hiva.chat/docs
echo "1. Testing https://docs.hiva.chat/docs"
curl -s -o /dev/null -w "%{http_code}" https://docs.hiva.chat/docs
echo " (expect: 200)"

# 2. Check docs.hiva.chat/redoc
echo "2. Testing https://docs.hiva.chat/redoc"
curl -s -o /dev/null -w "%{http_code}" https://docs.hiva.chat/redoc
echo " (expect: 200)"

# 3. Check OpenAPI JSON
echo "3. Testing https://docs.hiva.chat/openapi.json"
curl -s -o /dev/null -w "%{http_code}" https://docs.hiva.chat/openapi.json
echo " (expect: 200)"

# 4. Check API health
echo "4. Testing https://docs.hiva.chat/api/v1/health"
curl -s https://docs.hiva.chat/api/v1/health | jq .

# 5. Verify production does NOT have docs
echo "5. Testing https://api.hiva.chat/docs (should 404)"
curl -s -o /dev/null -w "%{http_code}" https://api.hiva.chat/docs
echo " (expect: 404)"

# 6. Verify production API works
echo "6. Testing https://api.hiva.chat/api/v1/health"
curl -s https://api.hiva.chat/api/v1/health | jq .

echo "=== Done ==="
```

### JWT Authorization Test

1. Open `https://docs.hiva.chat/docs` in browser
2. Click **Authorize** button
3. Enter JWT token:
   ```
   Bearer eyJhbGciOiJSUzI1NiIs...
   ```
4. Click **Authorize**
5. Find an endpoint (e.g., `GET /api/v1/agency/connections`)
6. Click **Try it out** → **Execute**
7. Verify response is 200 with data

---

## 7. Security & Best Practices

### Why Keep Docs Off in Production?

| Risk | Impact | Mitigation |
|------|--------|------------|
| Information disclosure | Attackers learn API structure | Disable docs in prod |
| Endpoint enumeration | Easier target for attacks | 404 on /docs, /redoc |
| Internal data exposure | Dev/test data in examples | Use read-only DB for docs |
| DoS via documentation | Heavy Swagger UI loads | Rate limiting, separate instance |

### Read-Only Database (Recommended)

```sql
-- Create read-only user for docs instance
CREATE USER hiva_readonly WITH PASSWORD 'secure_password';

-- Grant read-only access
GRANT CONNECT ON DATABASE hiva_db TO hiva_readonly;
GRANT USAGE ON SCHEMA public TO hiva_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO hiva_readonly;

-- Auto-grant for future tables
ALTER DEFAULT PRIVILEGES IN SCHEMA public 
  GRANT SELECT ON TABLES TO hiva_readonly;
```

### Rate Limiting Strategy

```nginx
# docs.hiva.chat.conf
limit_req_zone $binary_remote_addr zone=docs_limit:10m rate=10r/s;
limit_req zone=docs_limit burst=20 nodelay;

# Stricter for auth endpoints
limit_req_zone $binary_remote_addr zone=auth_limit:10m rate=5r/m;
location /api/v1/admin/login {
    limit_req zone=auth_limit;
    proxy_pass http://hiva_docs_backend;
}
```

### Basic Auth (Optional Extra Layer)

```bash
# Create password file
sudo apt-get install apache2-utils
sudo htpasswd -c /etc/nginx/.htpasswd-docs admin

# Add to nginx config
location / {
    auth_basic "HIVA API Documentation";
    auth_basic_user_file /etc/nginx/.htpasswd-docs;
    proxy_pass http://hiva_docs_backend;
}
```

### CI/CD Sync Strategy

```yaml
# .github/workflows/deploy-docs.yml
name: Deploy Docs Instance

on:
  push:
    branches: [main]
    paths:
      - 'services/ai/admin_chat/**'
      - 'services/ai/docs_instance/**'

jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      
      - name: Deploy Docs Instance
        run: |
          ssh ${{ secrets.SERVER_IP }} \
            "cd /opt/hiva/services/ai/docs_instance && \
             docker-compose -f docker-compose.docs.yml pull && \
             docker-compose -f docker-compose.docs.yml up -d"
```

---

## 8. Edge Cases & Troubleshooting

### Issue: Swagger Shows Wrong Server URL

**Symptoms:** "Try it out" uses `http://localhost:8002` instead of `https://docs.hiva.chat`

**Solution:**
```python
# In main.py, ensure correct server configuration
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    openapi_schema = get_openapi(...)
    
    # Explicitly set server URL
    openapi_schema["servers"] = [
        {"url": "https://docs.hiva.chat", "description": "Documentation"}
    ]
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi
```

### Issue: Blank Swagger Page / JS Errors

**Symptoms:** Page loads but UI is blank, console shows 404 errors

**Root Causes:**
1. **Wrong root_path**: FastAPI can't find static assets
2. **Proxy headers missing**: Nginx not forwarding correctly
3. **CORS blocked**: Browser security preventing CDN loads

**Solution:**
```python
# Ensure root_path is empty for docs instance
API_ROOT_PATH=""  # Not "/api/v1"
```

```nginx
# Ensure all proxy headers are set
proxy_set_header X-Forwarded-Host $host;
proxy_set_header X-Forwarded-Proto $scheme;
```

### Issue: Cold Start Delays

**Symptoms:** First request after idle period is slow (5-10s)

**Solutions:**
1. **Keepalive connections:**
```nginx
upstream hiva_docs_backend {
    server 127.0.0.1:8002;
    keepalive 32;  # Maintain persistent connections
}
```

2. **Health check pings:**
```bash
# Add to crontab (every 5 minutes)
*/5 * * * * curl -s https://docs.hiva.chat/api/v1/health > /dev/null
```

3. **Increase workers:**
```bash
UVICORN_WORKERS=4  # Instead of 2, if memory allows
```

### Issue: JWT Auth Not Working in Swagger

**Symptoms:** 401 Unauthorized even with valid token

**Solution:**
```python
# Ensure security scheme is defined in OpenAPI
def custom_openapi():
    openapi_schema = get_openapi(...)
    
    openapi_schema["components"]["securitySchemes"] = {
        "bearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT"
        }
    }
    
    # Apply globally
    openapi_schema["security"] = [{"bearerAuth": []}]
    
    return openapi_schema
```

### Issue: CORS Errors in Browser

**Symptoms:** 
```
Access to fetch at 'https://docs.hiva.chat/api/v1/...' 
from origin 'https://docs.hiva.chat' has been blocked by CORS policy
```

**Solution:**
```python
# In FastAPI CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://docs.hiva.chat",
        "https://hiva.chat",
        # Add any other origins that need access
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

### Quick Diagnostic Commands

```bash
# Check all endpoints respond correctly
curl -s https://docs.hiva.chat/ | jq .
curl -s https://docs.hiva.chat/docs | head -20
curl -s https://docs.hiva.chat/openapi.json | jq '.info.title'
curl -s https://docs.hiva.chat/api/v1/health | jq .

# Verify SSL certificate
openssl s_client -connect docs.hiva.chat:443 -servername docs.hiva.chat < /dev/null 2>/dev/null | openssl x509 -noout -text | grep -A2 "Subject Alternative Name"

# Check nginx error logs
sudo tail -f /var/log/nginx/docs.hiva.chat.error.log

# Check container logs
docker logs hiva-docs-instance -f
```

---

## Summary

You now have:
1. ✅ Production API at `api.hiva.chat` (no docs, 404 on /docs)
2. ✅ Documentation at `docs.hiva.chat` (full Swagger/ReDoc)
3. ✅ Same codebase, different configurations via env vars
4. ✅ Read-only DB access for security
5. ✅ Proper nginx proxy configuration
6. ✅ Cloudflare DNS and SSL setup

**Next Steps:**
- Test JWT authentication in Swagger UI
- Set up monitoring for the docs instance
- Configure CI/CD to deploy both instances on updates
- Consider adding IP whitelisting for extra security
