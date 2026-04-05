# HIVA Engine API Documentation - Dockerfile
# 
# Build:
#   docker build -t hiva-api-docs -f docs/api/Dockerfile .
#
# Run:
#   docker run -p 8001:8001 hiva-api-docs
#
# Access:
#   - Swagger UI: http://localhost:8001/docs
#   - ReDoc: http://localhost:8001/redoc

FROM python:3.12-slim as builder

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Create virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install dependencies
COPY docs/api/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Production stage
FROM python:3.12-slim as production

# Copy virtual environment from builder
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Set working directory
WORKDIR /app

# Copy application files
COPY docs/api/main_swagger.py /app/
COPY docs/api/openapi.yaml /app/

# Create non-root user for security
RUN useradd -m -u 1000 hiva && chown -R hiva:hiva /app
USER hiva

# Expose port
EXPOSE 8001

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8001/health/live')" || exit 1

# Run the application
CMD ["uvicorn", "main_swagger:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "4"]
