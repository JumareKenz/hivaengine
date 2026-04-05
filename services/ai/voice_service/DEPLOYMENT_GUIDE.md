# HIVA Voice Service - Deployment Guide

## Overview

The voice service is ready for deployment. Due to external dependency changes (Piper repo archived), manual model download is required before building.

## Prerequisites

- Docker 24.0+ with buildx
- 4GB+ RAM available for build
- 2GB disk space for models
- Access to HIVA internal network (admin_chat:8001)

## Step 1: Download Models Manually

Before building, download the TTS model:

```bash
cd /opt/hiva/services/ai/voice_service/models

# Download Whisper model (STT)
wget https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-medium-q5_0.bin

# Download Piper TTS model and config
wget https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/lessac/medium/en_US-lessac-medium.onnx
wget https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json

# Verify downloads
ls -la
```

Expected files:
- `ggml-medium-q5_0.bin` (~500MB)
- `en_US-lessac-medium.onnx` (~60MB)
- `en_US-lessac-medium.onnx.json` (~2KB)

## Step 2: Update Dockerfile (One-time)

Edit `Dockerfile` to remove the broken Piper download step:

```dockerfile
# Remove or comment out this section:
# RUN wget -q -O piper_linux_x86_64.tar.gz ...

# Replace with:
COPY models/piper/piper /usr/local/bin/piper
RUN chmod +x /usr/local/bin/piper
```

Or download Piper binary locally:

```bash
mkdir -p models/piper
cd models/piper
wget https://github.com/rhasspy/piper/releases/download/v1.2.0/piper_amd64.tar.gz
tar -xzf piper_amd64.tar.gz
chmod +x piper
```

## Step 3: Build Docker Image

```bash
cd /opt/hiva/services/ai/voice_service

# Build
docker build -t hiva-voice-service:latest .

# Verify
docker images | grep hiva-voice-service
```

## Step 4: Run Container

### Standalone (for testing)

```bash
docker run -d \
  --name hiva_voice_service \
  --network hiva_hiva_network \
  -p 8500:8500 \
  -e VOICE_PORT=8500 \
  -e VOICE_REDIS_URL=redis://hiva_redis:6379/5 \
  -e VOICE_NLP_SERVICE_URL=http://hiva_admin_chat:8001 \
  -e VOICE_JWT_PUBLIC_KEY_PATH=/run/secrets/jwt-public.pem \
  -v /opt/hiva/keys:/run/secrets:ro \
  hiva-voice-service:latest
```

### With Docker Compose (Production)

Add to `/opt/hiva/docker-compose.yml`:

```yaml
  voice_service:
    image: hiva-voice-service:latest
    container_name: hiva_voice_service
    environment:
      SERVICE_NAME: voice-service
      HOST: 0.0.0.0
      PORT: 8500
      VOICE_JWT_PUBLIC_KEY_PATH: /run/secrets/jwt-public.pem
      VOICE_JWT_ISSUER: hiva-auth
      VOICE_REDIS_URL: redis://redis:6379/5
      VOICE_NLP_SERVICE_URL: http://admin_chat:8001
      LOG_LEVEL: INFO
      LOG_FORMAT: json
    volumes:
      - ./keys:/run/secrets:ro
    ports:
      - "8500:8500"
    depends_on:
      redis:
        condition: service_healthy
      admin_chat:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8500/voice/health"]
      interval: 30s
      timeout: 10s
      retries: 5
      start_period: 60s
    networks:
      - hiva_network
    restart: unless-stopped
```

Then run:

```bash
cd /opt/hiva
docker compose up -d voice_service
```

## Step 5: Verify Deployment

```bash
# Check container status
docker ps | grep voice_service

# Check logs
docker logs -f hiva_voice_service

# Health check
curl http://localhost:8500/voice/health

# Expected response:
{
  "status": "healthy",
  "version": "1.0.0",
  "services": {
    "voice_service": "healthy",
    "stt": "healthy",
    "tts": "healthy",
    "nlp_bridge": "connected",
    "redis": "connected"
  }
}
```

## Step 6: Configure NGINX

Add to `/opt/hiva/services/ai/nginx_gateway/api_hiva_chat_with_platform.conf`:

```nginx
# Voice Service Routes
location /voice/stream {
    proxy_pass http://127.0.0.1:8500/voice/stream;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    proxy_buffering off;
}

location /voice/ {
    proxy_pass http://127.0.0.1:8500/voice/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    add_header Cache-Control "no-store" always;
}
```

Reload nginx:
```bash
sudo nginx -t && sudo nginx -s reload
```

## Step 7: Test Integration

```bash
cd /opt/hiva/services/ai/voice_service

# Install test dependencies
pip install websockets httpx

# Run integration test
python scripts/test_integration.py http://localhost:8500 --token <JWT_TOKEN>
```

## Troubleshooting

### Container won't start

```bash
# Check logs
docker logs hiva_voice_service

# Common issues:
# 1. Missing models - verify /app/models exists in container
# 2. Redis connection - check VOICE_REDIS_URL
# 3. JWT key - verify /run/secrets/jwt-public.pem is mounted
```

### NLP bridge connection failed

```bash
# Test connectivity to admin_chat
docker exec hiva_voice_service curl http://admin_chat:8001/health

# Should return 200 OK
```

### STT/TTS not working

```bash
# Check model files exist
docker exec hiva_voice_service ls -la /app/models/

# Test whisper
docker exec hiva_voice_service whisper-cli --help

# Test piper
docker exec hiva_voice_service piper --help
```

## Production Checklist

- [ ] Models downloaded and mounted correctly
- [ ] JWT public key mounted at `/run/secrets/jwt-public.pem`
- [ ] Redis accessible from voice_service container
- [ ] admin_chat:8001 accessible for NLP bridge
- [ ] NGINX routes configured and tested
- [ ] Health checks passing
- [ ] Logging configured (JSON format for production)
- [ ] Monitoring (Prometheus metrics) accessible
- [ ] SSL/WSS working for WebSocket

## Monitoring

Prometheus metrics available at:
- `http://localhost:8500/voice/metrics`

Key metrics:
- `hiva_voice_sessions_total` - Active sessions
- `hiva_voice_nlp_request_latency_seconds` - NLP latency
- `hiva_voice_nlp_errors_total` - Error count
- `hiva_voice_audio_duration_seconds` - Audio processed

## Support

For deployment issues:
1. Check logs: `docker logs hiva_voice_service`
2. Verify network: `docker network inspect hiva_hiva_network`
3. Test NLP: `curl http://admin_chat:8001/api/v1/chat/hiva-medichat -X POST ...`
