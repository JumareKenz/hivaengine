# HIVA Engine - Documentation Instance Quick Start

Deploy interactive API documentation at `https://docs.hiva.chat` in 5 minutes.

## Prerequisites

- Docker & Docker Compose installed
- Nginx installed on host
- Cloudflare account with `hiva.chat` domain
- SSL certificate for `hiva.chat` (Let's Encrypt)

## 5-Minute Deployment

### 1. Configure Environment (1 min)

```bash
cd /opt/hiva/services/ai/docs_instance
cp .env.example .env
nano .env  # Edit database URLs, API keys
```

### 2. Start Docs Instance (1 min)

```bash
./deploy.sh deploy
```

### 3. Configure DNS (1 min)

In Cloudflare:
- Add A record: `docs` → `<server-ip>`
- Enable proxy (orange cloud)

### 4. Deploy Nginx (1 min)

```bash
sudo cp nginx/docs.hiva.chat.conf /etc/nginx/sites-available/
sudo ln -s /etc/nginx/sites-available/docs.hiva.chat.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

### 5. Verify (1 min)

```bash
./verify.sh
```

## Result

| URL | Status |
|-----|--------|
| https://docs.hiva.chat/docs | ✅ Swagger UI |
| https://docs.hiva.chat/redoc | ✅ ReDoc |
| https://docs.hiva.chat/openapi.json | ✅ OpenAPI Spec |
| https://api.hiva.chat/docs | ✅ 404 (disabled) |

## Key Differences from Production

| Setting | Production | Docs Instance |
|---------|-----------|---------------|
| `ENABLE_API_DOCS` | `false` | `true` |
| Port | 8001 | 8002 |
| DB User | `hiva` (read/write) | `hiva_readonly` |
| Rate Limit | 100/min | 60/min |

## Commands

```bash
# Deploy
./deploy.sh deploy

# Update
./deploy.sh update

# Check status
./deploy.sh status

# View logs
./deploy.sh logs

# Stop
./deploy.sh stop

# Run verification
./deploy.sh verify
```

## Need Help?

See [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) for detailed instructions.
