# HIVA Engine API Documentation

Complete API documentation package for the HIVA Engine - Healthcare Intelligence & Analytics Platform.

## 📁 File Structure

```
docs/api/
├── README.md                    # This file
├── API_DOCUMENTATION.md         # Comprehensive API documentation
├── openapi.yaml                 # OpenAPI 3.0 specification
├── main_swagger.py              # FastAPI app with Swagger UI
├── examples_curl.md             # cURL examples
├── examples_python.py           # Python client examples
├── examples_javascript.js       # JavaScript/Node.js examples
└── requirements.txt             # Python dependencies
```

## 🚀 Quick Start

### 1. Install Dependencies

```bash
pip install fastapi uvicorn pyyaml pydantic requests
```

### 2. Start the API Server

```bash
# From the repository root
python docs/api/main_swagger.py

# Or with uvicorn directly
uvicorn docs.api.main_swagger:app --host 0.0.0.0 --port 8001 --reload
```

### 3. Access Documentation

Open your browser and navigate to:

- **Swagger UI (Interactive)**: http://localhost:8001/docs
- **ReDoc (Clean Docs)**: http://localhost:8001/redoc
- **OpenAPI JSON**: http://localhost:8001/openapi.json

![Swagger UI Preview](https://fastapi.tiangolo.com/img/index/index-01-swagger-ui-simple.png)

## 📖 Documentation Overview

### API_DOCUMENTATION.md
Complete API reference including:
- Authentication methods
- All endpoint descriptions
- Request/response schemas
- Error handling
- Rate limiting
- Data models
- Client examples
- Deployment guide

### openapi.yaml
OpenAPI 3.0 specification that can be:
- Imported into Postman
- Used with Swagger UI
- Processed by code generators
- Validated with OpenAPI tools

### Client Examples

| File | Language | Use Case |
|------|----------|----------|
| `examples_curl.md` | cURL | Quick testing, shell scripts |
| `examples_python.py` | Python | Backend integration, data science |
| `examples_javascript.js` | JavaScript | Frontend, Node.js applications |

## 🔑 Authentication

The API uses JWT Bearer authentication:

```bash
# 1. Login to get token
curl -X POST http://localhost:8001/api/v1/admin/login \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "your_password"}'

# 2. Use token in subsequent requests
curl -X GET http://localhost:8001/api/v1/agency/connections \
  -H "Authorization: Bearer eyJhbGciOiJSUzI1NiIs..."
```

## 🔌 Key Endpoints

### Health & Monitoring
| Endpoint | Description |
|----------|-------------|
| `GET /` | Service information |
| `GET /health` | Health check |
| `GET /health/live` | Kubernetes liveness probe |
| `GET /health/ready` | Kubernetes readiness probe |
| `GET /metrics` | Prometheus metrics |

### Admin Chat
| Endpoint | Description |
|----------|-------------|
| `POST /api/v1/admin/query` | Natural language to SQL |
| `GET /api/v1/admin/schema` | Database schema |

### Agency Connections
| Endpoint | Description |
|----------|-------------|
| `GET /api/v1/agency/connections` | List connections |
| `POST /api/v1/agency/connections` | Create connection |
| `POST /api/v1/agency/connections/test` | Test connection |
| `GET /api/v1/agency/connections/{id}/schema` | Get schema |

### Agency Chat & Insights
| Endpoint | Description |
|----------|-------------|
| `POST /api/v1/agency/chat/query` | NL query against org DB |
| `POST /api/v1/agency/insights/generate` | Pre-built analytics |

### Chatbot Management
| Endpoint | Description |
|----------|-------------|
| `GET /api/v1/chatbots` | List chatbots |
| `POST /api/v1/chatbots` | Create chatbot |
| `POST /api/v1/chatbots/{id}/activate` | Activate chatbot |
| `POST /api/v1/chatbots/{id}/pause` | Pause chatbot |

## 🧪 Testing

### Run Python Examples

```bash
# Set environment variables
export HIVA_BASE_URL=http://localhost:8001
export HIVA_USERNAME=admin
export HIVA_PASSWORD=demo_password

# Run examples
python docs/api/examples_python.py
```

### Run JavaScript Examples

```bash
# Set environment variables
export HIVA_BASE_URL=http://localhost:8001

# Run examples (Node.js 18+)
node docs/api/examples_javascript.js
```

### Using cURL

See [examples_curl.md](examples_curl.md) for comprehensive cURL examples.

## 🐳 Docker Deployment

### Build Image

```bash
docker build -t hiva-api-docs -f docs/api/Dockerfile .
```

### Run Container

```bash
docker run -p 8001:8001 hiva-api-docs
```

### Docker Compose

```yaml
version: "3.9"
services:
  hiva-api-docs:
    build:
      context: .
      dockerfile: docs/api/Dockerfile
    ports:
      - "8001:8001"
    environment:
      - HIVA_ENV=development
```

## ☸️ Kubernetes Deployment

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
        livenessProbe:
          httpGet:
            path: /health/live
            port: 8001
        readinessProbe:
          httpGet:
            path: /health/ready
            port: 8001
```

## 📊 API Features

### Interactive Documentation
- **Try it out** functionality in Swagger UI
- Request/response examples
- Authentication integration
- Model schemas with validation rules

### Security
- JWT Bearer authentication
- Rate limiting with headers
- PII redaction
- AES-256-GCM encryption

### Monitoring
- Prometheus metrics endpoint
- Kubernetes-compatible health probes
- Rate limit tracking
- Request tracing

## 🛠️ Development

### Adding New Endpoints

1. Define the endpoint in `main_swagger.py`:
```python
@app.post("/api/v1/new-endpoint", tags=["New Category"])
async def new_endpoint(request: MyRequestModel):
    return {"result": "success"}
```

2. Update the OpenAPI spec in `openapi.yaml`:
```yaml
/api/v1/new-endpoint:
  post:
    tags:
      - New Category
    requestBody:
      content:
        application/json:
          schema:
            $ref: '#/components/schemas/MyRequestModel'
```

3. Add client examples in `examples_*.py/js`

### Regenerating OpenAPI

```python
# Get OpenAPI JSON from running server
curl http://localhost:8001/openapi.json > openapi_generated.json

# Convert to YAML
pip install pyyaml
python -c "import json, yaml; print(yaml.dump(json.load(open('openapi_generated.json'))))" > openapi.yaml
```

## 🔧 Troubleshooting

### Port Already in Use
```bash
# Find process using port 8001
lsof -i :8001

# Kill process or use different port
uvicorn docs.api.main_swagger:app --port 8002
```

### Import Errors
```bash
# Ensure you're running from repo root
export PYTHONPATH=/opt/hiva:$PYTHONPATH
python docs/api/main_swagger.py
```

### CORS Issues
The API is configured to allow all origins in development. For production, update:
```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://yourdomain.com"],
    ...
)
```

## 📚 Additional Resources

- [FastAPI Documentation](https://fastapi.tiangolo.com/)
- [OpenAPI Specification](https://swagger.io/specification/)
- [Swagger UI](https://swagger.io/tools/swagger-ui/)
- [ReDoc](https://github.com/Redocly/redoc)

## 🤝 Contributing

1. Update documentation for any API changes
2. Add examples for new endpoints
3. Test with Swagger UI before committing
4. Update OpenAPI spec to match implementation

## 📄 License

This documentation is part of the HIVA Engine project.

---

<p align="center">
  <sub>Built with ❤️ for Healthcare Analytics in Nigeria</sub>
</p>
