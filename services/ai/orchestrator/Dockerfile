# Build context MUST be /opt/hiva/services/ai/ (the parent of both `orchestrator/` and
# `shared/`), e.g.:  docker build -f orchestrator/Dockerfile -t hiva-orchestrator .
# The orchestrator imports the repo-local `shared` package as a sibling directory
# (see app/core/bootstrap.py), not as a pip package, so both must land under /app together.
FROM python:3.12-slim

WORKDIR /app

COPY orchestrator/requirements.txt orchestrator/requirements.txt
RUN pip install --no-cache-dir -r orchestrator/requirements.txt

COPY orchestrator /app/orchestrator
COPY shared /app/shared

WORKDIR /app/orchestrator
ENV PYTHONPATH=/app

EXPOSE 8700

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8700", "--workers", "2"]
