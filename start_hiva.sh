#!/bin/bash
#
# HIVA Service Start Script
# Includes all 7 fixes with GPT OSS Models
#

cd /opt/hiva/services/ai

# Load environment
if [ -f .env ]; then
    export $(cat .env | grep -v '^#' | xargs)
    echo "✅ Environment loaded from .env"
else
    echo "⚠️  No .env file found"
fi

# Verify key is set
if [ -z "$GROQ_API_KEY" ]; then
    echo "❌ GROQ_API_KEY not set!"
    exit 1
fi

echo ""
echo "✅ GROQ_API_KEY: ${GROQ_API_KEY:0:15}...${GROQ_API_KEY: -6}"
echo "✅ Primary Model: ${GROQ_MODELS%%\[*}"  # Extract first model
echo ""

# Activate virtual environment
source .venv/bin/activate

# Start service
echo "🚀 Starting HIVA Service with GPT OSS..."
echo "   Port: 8000"
echo "   URL: http://localhost:8000"
echo "   Health: http://localhost:8000/health"
echo ""
echo "Models:"
echo "  🟢 Primary: openai/gpt-oss-20b"
echo "  ⚪ Fallback: openai/gpt-oss-120b"
echo "  ⚪ Fallback: llama-3.3-70b-versatile"
echo ""
echo "Press Ctrl+C to stop"
echo ""

uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
