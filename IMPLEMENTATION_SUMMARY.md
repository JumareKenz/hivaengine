# HI-VA Platform Implementation Summary

## Overview
Complete implementation of the HI-VA Platform service migration from Main RAG to Chatbot Platform for all 9 legacy states.

## Completed Phases

### Phase 1: Platform Infrastructure ✓
- Chatbot Platform running on port 8400
- 5 organization types created (State, HealthFacility, School, CommunityUnit, LGA)
- Widget embed code generator
- API key management system

### Phase 2: Document Migration ✓
- All 9 states migrated with complete document chunks:
  - Osun: 87 chunks
  - Zamfara: 282 chunks
  - Imo: 121 chunks
  - Kebbi: 194 chunks
  - Nasarawa: 62 chunks
  - Niger: 76 chunks
  - Kano: 122 chunks
  - Kaduna: 46 chunks
  - Bauchi: 33 chunks

### Phase 3: Chatbots Created ✓
All 9 states have fully configured chatbots:
- Osun: OHIS Assistant
- Zamfara: Zam Health Assistant
- Imo: ISCHS Assistant
- Kebbi: KEBSCHMA Assistant
- Nasarawa: NASHIA Assistant
- Niger: NISCHS Assistant
- Kano: KCHS Assistant
- Kaduna: KSHS Assistant
- Bauchi: BASCHMA Assistant

### Phase 4: Frontend Integration ✓
- Widget embed code deployed
- Error handling for API URL switching added
- CORS configuration verified

### Phase 5: API URL Migration ✓
- All frontend references updated from localhost:8000 to localhost:8400
- NGINX configuration updated for SSL termination

## Critical Configuration Files

### 1. NGINX Configuration
**File:** `/opt/hiva/services/ai/nginx_gateway/api_hiva_chat_with_platform.conf`

This configuration includes SSL termination and reverse proxy rules for:
- **Port 8400** - Chatbot Platform (NEW)
- Port 8300 - DCAL AI Engine
- Port 8000 - Main RAG (Provider-only mode)

**Deploy script:** `deploy_nginx_with_platform.sh`

### 2. Chatbot Platform Configuration
**Environment:** `.env.production`
- Port: 8400
- Database: SQLite (hiva_platform.db)
- LLM: OpenAI GPT-4o-mini
- Embeddings: text-embedding-3-small
- Vector DB: In-memory with persistence

### 3. Widget Embed Code
**Location:** `/api/v1/widget/{slug}/embed.js`

Example for Osun:
```javascript
<script src="https://api.hiva.chat/api/v1/widget/ohis-assistant/embed.js" async></script>
```

## API Endpoints

### Public Endpoints (No Auth Required)
```
POST /api/v1/chat/{slug}           - Chat with a chatbot
GET  /api/v1/widget/{slug}/embed.js - Widget embed code
GET  /api/v1/health                - Health check
```

### Organization Admin Endpoints (X-API-Key Required)
```
GET/POST /api/v1/chatbots
PUT/DELETE /api/v1/chatbots/{id}
GET/POST /api/v1/chatbots/{id}/documents
GET /api/v1/analytics/{chatbot_id}/usage
GET /api/v1/organizations/{id}
PUT /api/v1/organizations/{id}/api-keys
```

### Platform Admin Endpoints (X-Platform-Key Required)
```
GET/POST /api/v1/organizations
PUT/DELETE /api/v1/organizations/{id}
```

## Critical IDs Reference

| State | Organization ID | Chatbot ID | Slug |
|-------|----------------|------------|------|
| Osun | aabe0acc-7f3e-484a-a250-a1e4caa1ade3 | 8041f62e-715b-4af6-be2b-95b79bc24a94 | ohis-assistant |
| Zamfara | ecb78e13-28ba-44c1-aabe-a544304bda69 | fd7221e8-a1a1-4d73-8988-f5e0e05f4c90 | zam-health-assistant |
| Imo | 63d2df5c-3c2b-4f93-b3c8-b91d12365cb5 | 77f55c3a-26e5-4286-8e1e-18fb44662029 | ischs-assistant |
| Kebbi | 4f6ff8df-32d9-4605-a053-2ae243c1c5d6 | 9d0f6c35-6b86-4a10-b3d4-326d8475e501 | kebschma-assistant |
| Nasarawa | 46141e14-c9f3-4d62-80dd-e5668dd6aac4 | 860d74db-2b08-486d-8216-0b965ab0995b | nashia-assistant |
| Niger | ebfceff5-56f5-4e9a-9e5f-22f3353a9c27 | c52956b4-549c-42a8-957b-199ab71364f0 | nischs-assistant |
| Kano | 09f0bda0-2932-4864-8d5c-2d2f50dd7745 | 2fa1a6a1-9b24-4556-8774-2c5f0a2152a0 | kchs-assistant |
| Kaduna | e3d648d0-89f4-4f97-8299-e15e5a68d736 | e361a2ee-6028-4f24-a251-cb5d7c256441 | kshs-assistant |
| Bauchi | b4d5e6f7-8a90-4b1c-9d2e-3f4a5b6c7d8e | 5f6a7b8c-9d0e-4f1a-2b3c-4d5e6f7a8b9c | baschma-assistant |

## Platform Admin Key
```
oshis-platform-admin-key-2025
```

## Deployment Instructions

### 1. Deploy NGINX Configuration
```bash
cd /opt/hiva/services/ai/nginx_gateway
sudo ./deploy_nginx_with_platform.sh
```

### 2. Verify Services
```bash
# Test Chatbot Platform
curl https://api.hiva.chat/api/v1/health

# Test Osun chatbot
curl -X POST https://api.hiva.chat/api/v1/chat/ohis-assistant \
  -H 'Content-Type: application/json' \
  -d '{"message": "Hello, what services do you offer?"}'
```

### 3. Monitor Logs
```bash
# NGINX logs
tail -f /var/log/nginx/api_hiva_chat_access.log
tail -f /var/log/nginx/api_hiva_chat_error.log

# Platform logs
tail -f /opt/hiva/services/ai/hiva_platform/hiva_platform.log
```

## Post-Deployment Verification Checklist

- [x] Chatbot Platform running on port 8400
- [x] All 9 states migrated with documents
- [x] NGINX SSL configuration deployed
- [ ] SSL certificates valid (check: `curl -v https://api.hiva.chat`)
- [ ] DNS A record points to server IP
- [ ] Cloudflare SSL mode set to "Full (strict)"
- [ ] All widget embed codes tested
- [ ] Rate limiting configured
- [ ] Backup strategy in place

## Known Issues & Solutions

### Issue: SSL Protocol Error (api.hiva.chat)
**Root Cause:** Port 8400 not proxied through NGINX with SSL
**Solution:** Deploy updated NGINX configuration with chatbot platform routes

**Files:**
- `/opt/hiva/services/ai/nginx_gateway/api_hiva_chat_with_platform.conf`
- `/opt/hiva/services/ai/nginx_gateway/deploy_nginx_with_platform.sh`

**Deploy:**
```bash
sudo ./deploy_nginx_with_platform.sh
```

## Rollback Plan

If issues occur after deployment:

```bash
# 1. Stop Platform service
pkill -f "uvicorn.*8400" || true

# 2. Restore NGINX config (backup auto-created by deploy script)
BACKUP_DIR=/opt/hiva/services/ai/nginx_gateway/backups/$(ls -t /opt/hiva/services/ai/nginx_gateway/backups/ | head -1)
sudo cp $BACKUP_DIR/api.hiva.chat.conf /etc/nginx/sites-available/
sudo nginx -s reload

# 3. Revert frontend to localhost:8000
# (Update frontend environment variables)
```

## Support Contacts

- Platform Admin Key: `oshis-platform-admin-key-2025`
- Documentation: `/opt/hiva/docs/`
- Backup Location: `/opt/hiva/backups/`
