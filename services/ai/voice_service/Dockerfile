# HIVA Voice Service Dockerfile — Cloud-only mode
#
# No whisper.cpp build stage.  No Piper binary.  No model files.
# STT: Groq / OpenAI Whisper API
# TTS: ElevenLabs / Google Cloud TTS / gTTS
# VAD: Silero VAD (CPU, ~50 MB, downloaded at first start from torch.hub)
#
# Build time:  ~3 min  (was ~20 min with whisper.cpp compilation)
# Image size:  ~1.2 GB (was ~3.5 GB with model files)

FROM python:3.12-slim-bookworm

# Security: run as non-root
RUN groupadd -r hiva && useradd -r -g hiva hiva

# Runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    # SSL certificates (required for cloud API calls)
    ca-certificates \
    # Health-check probe
    curl \
    # gTTS and torch may need these audio libs
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

WORKDIR /app

# Install Python dependencies (layer-cached)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/ ./app/

# Prometheus multiprocess directory
RUN mkdir -p /tmp/prometheus /app/logs \
    && chown -R hiva:hiva /app /tmp/prometheus

# torch.hub cache — pre-create with correct ownership so Silero VAD can write
RUN mkdir -p /home/hiva/.cache/torch/hub \
    && chown -R hiva:hiva /home/hiva

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    VOICE_PORT=8500 \
    VOICE_HOST=0.0.0.0 \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus \
    HOME=/home/hiva

USER hiva

EXPOSE 8500

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:8500/voice/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8500", "--workers", "2"]
