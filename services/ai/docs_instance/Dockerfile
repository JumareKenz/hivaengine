FROM python:3.12-slim

WORKDIR /app

# Install dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev curl \
    && rm -rf /var/lib/apt/lists/*

# Copy admin_chat
COPY services/ai/admin_chat /app/

# Install Python packages
RUN pip install --no-cache-dir \
    fastapi uvicorn pydantic pydantic-settings sqlalchemy asyncpg aiomysql redis \
    httpx aiohttp python-jose[cryptography] passlib python-multipart pyyaml python-dotenv \
    matplotlib plotly pillow kaleido pyjwt hvac APScheduler pytz cryptography alembic

# Create patched main.py with docs enabled
RUN cat > main_docs.py << 'EOF'
"""
HIVA Docs Instance - Admin Chat with Documentation Enabled
"""
import os
import sys

# Read original main.py and patch it
with open('main.py', 'r') as f:
    content = f.read()

# Patch: Add docs URLs to FastAPI initialization
content = content.replace(
    'app = FastAPI(\n    title="Hiva Admin Chat API",\n    description="Natural language to SQL analytics for internal staff",\n    version="2.1.0",\n    lifespan=lifespan\n)',
    'app = FastAPI(\n    title="HIVA Engine API",\n    description="Healthcare Intelligence & Analytics Platform",\n    version="2.1.0",\n    lifespan=lifespan,\n    docs_url="/docs",\n    redoc_url="/redoc",\n    openapi_url="/openapi.json"\n)'
)

# Execute the patched content
exec(content)

# Add custom OpenAPI schema
from fastapi.openapi.utils import get_openapi

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    
    # Add server
    schema["servers"] = [{"url": "https://docs.hiva.chat", "description": "Documentation"}]
    
    # Add security
    if "components" not in schema:
        schema["components"] = {}
    
    schema["components"]["securitySchemes"] = {
        "bearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "JWT token from /api/v1/admin/login"
        }
    }
    schema["security"] = [{"bearerAuth": []}]
    
    app.openapi_schema = schema
    return schema

app.openapi = custom_openapi
print("✓ Docs instance loaded with documentation enabled")
EOF

EXPOSE 8002

CMD ["python", "-m", "uvicorn", "main_docs:app", "--host", "0.0.0.0", "--port", "8002", "--workers", "2"]
