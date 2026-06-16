"""Aggregate all API v1 routers."""

from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.api.v1.organizations import router as organizations_router
from app.api.v1.chatbots import router as chatbots_router
from app.api.v1.documents import router as documents_router
from app.api.v1.conversations import router as conversations_router
from app.api.v1.query import router as query_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.billing import router as billing_router
from app.api.v1.widget import router as widget_router
from app.api.v1.agency import router as agency_router
from app.api.v1.agent import router as agent_router
from app.api.v1.connections import router as connections_router
from app.api.v1.languages import router as languages_router
from app.api.v1.voice import router as voice_router
from app.api.v1.whatsapp import router as whatsapp_router
from app.api.v1.vetting import router as vetting_router

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(health_router)
api_router.include_router(organizations_router)
api_router.include_router(chatbots_router)
api_router.include_router(documents_router)
api_router.include_router(conversations_router)
api_router.include_router(query_router)
api_router.include_router(analytics_router)
api_router.include_router(billing_router)
api_router.include_router(widget_router)
api_router.include_router(agency_router)
api_router.include_router(agent_router)
# DB connection management — must be included AFTER agency_router
# (all paths are /agency/connections/* so no conflicts with existing /agency/* routes)
api_router.include_router(connections_router)
api_router.include_router(languages_router)
api_router.include_router(voice_router)
api_router.include_router(whatsapp_router)
# AI Vetting service for claims processing
api_router.include_router(vetting_router)
