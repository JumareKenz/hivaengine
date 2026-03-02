# Quick Start Guide - HIVA Chatbots

Get both chatbots running in 5 minutes.

## Prerequisites

- Python 3.10+
- Groq API key (get free at https://console.groq.com)

## Step 1: Setup

```bash
# Navigate to AI services
cd services/ai

# Create virtual environment
python -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
pip install rank-bm25
```

## Step 2: Configure

```bash
# Copy environment template
cd chatbots
cp .env.example .env

# Edit .env and add your GROQ_API_KEY
# For Provider Chatbot, also set PROVIDER_API_KEY
```

## Step 3: Run HIVA Public Chatbot

Terminal 1:
```bash
cd hiva_chatbot
uvicorn main:app --host 0.0.0.0 --port 8004 --reload
```

Test:
```bash
curl http://localhost:8004/health

curl -X POST http://localhost:8004/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "What is health insurance?"}'
```

## Step 4: Run Provider Chatbot

Terminal 2:
```bash
cd provider_chatbot
uvicorn main:app --host 0.0.0.0 --port 8005 --reload
```

Add documents (optional):
```bash
# Create knowledge base directory
mkdir -p /path/to/your/docs

# Add .txt, .md, or .json files
echo '{"question": "How do I submit a claim?", "answer": "Log in to the portal..."}' > /path/to/your/docs/faq.json

# Or use the existing path: app/rag/faqs/providers
```

Ingest documents:
```bash
curl -X POST http://localhost:8005/api/v1/ingest \
  -H "Authorization: Bearer your_provider_api_key" \
  -H "Content-Type: application/json" \
  -d '{"clear_existing": false}'
```

Test:
```bash
curl http://localhost:8005/health

curl -X POST http://localhost:8005/api/v1/chat \
  -H "Authorization: Bearer your_provider_api_key" \
  -H "Content-Type: application/json" \
  -d '{"message": "How do I submit a claim?"}'
```

## Step 5: Access Documentation

- HIVA Chatbot: http://localhost:8004/docs
- Provider Chatbot: http://localhost:8005/docs

## Common Commands

```bash
# Run both with Docker
docker-compose up -d

# View logs
docker-compose logs -f

# Stop services
docker-compose down

# Test HIVA Chatbot
curl -X POST http://localhost:8004/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "What are symptoms of malaria?"}'

# Test Provider Chatbot
curl -X POST http://localhost:8005/api/v1/chat \
  -H "Authorization: Bearer your_key" \
  -H "Content-Type: application/json" \
  -d '{"message": "How do I check enrollee eligibility?"}'
```

## Troubleshooting

**"No module named 'rank_bm25'"**
```bash
pip install rank-bm25
```

**"GROQ_API_KEY not set"**
- Check your `.env` file
- Ensure `export $(cat .env | xargs)` was run

**"No documents in store"** (Provider Chatbot)
```bash
# Run ingestion first
curl -X POST http://localhost:8005/api/v1/ingest \
  -H "Authorization: Bearer your_key" \
  -d '{"clear_existing": false}'
```

**Port already in use**
```bash
# Find process using port
lsof -i :8002

# Kill it or use different port
uvicorn main:app --port 8004
```

## Next Steps

1. Read [README.md](README.md) for detailed documentation
2. See [DEPLOYMENT.md](DEPLOYMENT.md) for production setup
3. Customize the knowledge base for your needs

---

**Done!** Both chatbots should now be running. 🎉
