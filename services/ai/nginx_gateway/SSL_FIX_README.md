# SSL Fix for api.hiva.chat - Chatbot Platform

## Problem
Frontend cannot access chatbot platform on port 8400 via HTTPS because NGINX lacks routes to proxy requests.

**Error:** `SSL Protocol Error` when accessing `https://api.hiva.chat/api/v1/chat/{slug}`

## Solution
Add NGINX location blocks to proxy `/api/v1/chat/*` and other platform endpoints to port 8400.

## Quick Deploy

```bash
cd /opt/hiva/services/ai/nginx_gateway
sudo ./deploy_nginx_with_platform.sh
```

## Manual Deploy (if script fails)

```bash
# 1. Backup existing config
sudo cp /etc/nginx/sites-available/api.hiva.chat.conf \
        /etc/nginx/sites-available/api.hiva.chat.conf.bak.$(date +%Y%m%d)

# 2. Copy new config
sudo cp api_hiva_chat_with_platform.conf \
        /etc/nginx/sites-available/api.hiva.chat.conf

# 3. Enable site
sudo ln -sf /etc/nginx/sites-available/api.hiva.chat.conf \
            /etc/nginx/sites-enabled/api.hiva.chat.conf

# 4. Test config
sudo nginx -t

# 5. Reload NGINX
sudo systemctl reload nginx
```

## Test After Deploy

```bash
# Test health endpoint
curl https://api.hiva.chat/api/v1/health

# Test Osun chatbot
curl -X POST https://api.hiva.chat/api/v1/chat/ohis-assistant \
  -H 'Content-Type: application/json' \
  -d '{"message": "Hello"}'

# Test Zamfara chatbot
curl -X POST https://api.hiva.chat/api/v1/chat/zam-health-assistant \
  -H 'Content-Type: application/json' \
  -d '{"message": "What services are available?"}'
```

## Routes Added

| Route | Destination | Purpose |
|-------|-------------|---------|
| `/api/v1/chat/*` | port 8400 | Public chat endpoints |
| `/api/v1/widget/*` | port 8400 | Widget embed code |
| `/api/v1/health` | port 8400 | Health check |
| `/api/v1/chatbots/*` | port 8400 | Org admin endpoints |
| `/api/v1/organizations/*` | port 8400 | Platform admin endpoints |
| `/api/v1/analytics/*` | port 8400 | Analytics endpoints |
| `/api/queues/*` | port 8300 | DCAL AI Engine (existing) |
| `/api/v1/providers/*` | port 8000 | Main RAG Provider (existing) |

## SSL Certificate

Certificates are configured at:
- `/etc/letsencrypt/live/api.hiva.chat/fullchain.pem`
- `/etc/letsencrypt/live/api.hiva.chat/privkey.pem`

**Verify SSL:**
```bash
openssl s_client -connect api.hiva.chat:443 -servername api.hiva.chat
```

## Cloudflare Configuration

Ensure Cloudflare SSL mode is set to **"Full (strict)"**:
1. Login to Cloudflare dashboard
2. Select domain: api.hiva.chat
3. Go to SSL/TLS → Overview
4. Set mode to "Full (strict)"

## Rollback

```bash
# Restore from backup
BACKUP=$(ls -t /etc/nginx/sites-available/api.hiva.chat.conf.bak.* | head -1)
sudo cp $BACKUP /etc/nginx/sites-available/api.hiva.chat.conf
sudo nginx -s reload
```

## Troubleshooting

### Issue: "No such file or directory" for SSL certificates
```bash
# Check certificates exist
ls -la /etc/letsencrypt/live/api.hiva.chat/

# If missing, obtain new certificates
sudo certbot certonly --standalone -d api.hiva.chat
```

### Issue: "connection refused" to port 8400
```bash
# Check if chatbot platform is running
curl http://127.0.0.1:8400/api/v1/health

# If not running, start it
cd /opt/hiva/services/ai/hiva_platform
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8400 --reload
```

### Issue: CORS errors in browser
The new config includes proper CORS headers. If still seeing errors:
```bash
# Check response headers
curl -I -X OPTIONS https://api.hiva.chat/api/v1/chat/ohis-assistant \
  -H "Origin: https://your-frontend.com"
```
