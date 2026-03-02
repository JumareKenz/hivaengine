"""
HIVA AI - Provider RAG & Clinical PPH Service
Powered by Groq API

State-specific chatbots have been migrated to the Chatbot Platform (port 8400).
This service now handles only Provider RAG and Clinical PPH.
"""
import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from contextlib import asynccontextmanager
from .api.v1.providers.kb import router as providers_kb_router
from .api.v1.clinical_pph import router as clinical_pph_router
from .core import config

# Groq API configuration
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("HIVA AI (Provider RAG + Clinical PPH) starting...")

    # Initialize Provider RAG Service (production-grade, zero-hallucination)
    try:
        from .providers_rag.service import initialize_provider_rag_service
        await initialize_provider_rag_service()
        print("Provider RAG Service initialized")
    except Exception as e:
        print(f"Provider RAG Service initialization: {e}")

    yield

    print("HIVA AI shutting down...")


app = FastAPI(
    title=config.settings.SERVICE_NAME,
    description="HIVA AI — Provider RAG & Clinical PPH (state chatbots on platform :8400)",
    version="4.0.0",
    lifespan=lifespan,
)

# ==================== CORS ====================
allowed_origins = config.settings.ALLOWED_ORIGINS + [
    "http://localhost:3000", "http://localhost:3001", "https://hiva-two.vercel.app",
    "http://localhost:5173", "http://localhost:8080", "http://127.0.0.1:3000",
    "http://127.0.0.1:5173", "https://ai.hiva.chat",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==================== ROUTERS ====================
app.include_router(providers_kb_router, prefix="/api/v1/providers")
app.include_router(clinical_pph_router, prefix="/api/v1")

# ==================== FRONTEND ====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "rag")
if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

@app.get("/")
def read_index():
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    return FileResponse(index_path) if os.path.exists(index_path) else {"message": "HIVA Provider RAG is live"}

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "provider-rag",
        "model": config.settings.LLM_MODEL,
        "backend": "Groq API",
        "endpoint": GROQ_BASE_URL,
        "state_chatbots": "migrated to platform :8400",
    }
