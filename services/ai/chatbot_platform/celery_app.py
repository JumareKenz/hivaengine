"""Celery configuration for background document processing and scheduled tasks."""

from celery import Celery
from celery.schedules import crontab

from app.core.config import settings

celery = Celery(
    "chatbot_platform",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
)

celery.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_routes={
        "app.tasks.document_tasks.*": {"queue": "documents"},
        "app.tasks.analytics_tasks.*": {"queue": "analytics"},
        "app.tasks.cleanup_tasks.*": {"queue": "cleanup"},
    },
    beat_schedule={
        "daily-analytics": {
            "task": "app.tasks.analytics_tasks.compute_daily_analytics",
            "schedule": crontab(hour=2, minute=0),
        },
        "weekly-cleanup": {
            "task": "app.tasks.cleanup_tasks.purge_expired_data",
            "schedule": crontab(hour=3, minute=0, day_of_week=0),
        },
        # P3-4: scan for INDEXING_PARTIAL documents and retry Qdrant write every 30 min
        "retry-partial-qdrant-index": {
            "task": "app.tasks.document_tasks.scan_and_retry_partial_task",
            "schedule": crontab(minute="*/30"),
        },
    },
)

celery.autodiscover_tasks(["app.tasks"])
