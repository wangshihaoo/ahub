"""Celery application configured from .env (Redis broker + Redis result backend)."""

from __future__ import annotations

from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "ahub",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.ingest"],
)
celery_app.conf.update(
    task_default_queue=settings.celery_queue,
    task_routes={"app.tasks.ingest.*": {"queue": settings.celery_queue}},
    task_track_started=True,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=True,
    timezone="Asia/Shanghai",
    enable_utc=True,
)
