"""Aggregate all super admin v1 routers."""

from fastapi import APIRouter

from app.api.v1 import (
    alerts,
    analytics,
    audit,
    auth,
    billing,
    channels,
    languages,
    monitoring,
    rag,
    services,
    settings,
    states,
    users,
)

api_router = APIRouter(prefix="/api/v1/admin")

api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(billing.router)
api_router.include_router(monitoring.router)
api_router.include_router(states.router)
api_router.include_router(services.router)
api_router.include_router(rag.router)
api_router.include_router(analytics.router)
api_router.include_router(audit.router)
api_router.include_router(settings.router)
api_router.include_router(languages.router)
api_router.include_router(channels.router)
api_router.include_router(alerts.router)
