"""
Portal API router — /api/v1/portal/

Aggregates all portal sub-routers under a single prefix.
"""
from fastapi import APIRouter

from .auth import router as auth_router
from .connections import router as connections_router
from .schedule import router as schedule_router
from .export import router as export_router
from .report_builder import router as report_builder_router
from .chat import router as chat_router
from .chat_sessions import router as chat_sessions_router
from .report_jobs import router as report_jobs_router
from .test_report import router as test_report_router
from .dhis2 import router as dhis2_router
from .users import router as users_router
from .nlq import router as nlq_router
from .notifications import router as notifications_router

portal_router = APIRouter(prefix="/api/v1/portal", tags=["portal"])

portal_router.include_router(auth_router)
portal_router.include_router(connections_router)
portal_router.include_router(schedule_router)
portal_router.include_router(export_router)
portal_router.include_router(report_builder_router)
portal_router.include_router(chat_router)
portal_router.include_router(chat_sessions_router)
portal_router.include_router(report_jobs_router)
portal_router.include_router(test_report_router)
portal_router.include_router(dhis2_router)
portal_router.include_router(users_router)
portal_router.include_router(nlq_router)
portal_router.include_router(notifications_router)
