"""Celery task status endpoint backed by Redis result backend."""

from __future__ import annotations

from celery.result import AsyncResult
from fastapi import APIRouter

from app.schemas import TaskStatus
from app.services.errors import UpstreamServiceError
from app.tasks.celery_app import celery_app

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("/{task_id}", response_model=TaskStatus)
def get_task_status(task_id: str):
    try:
        result = AsyncResult(task_id, app=celery_app)
        state = result.state
        ready = result.ready()
        successful = bool(result.successful()) if ready else None
        payload = None
        error = None
        if ready:
            if successful:
                raw = result.result
                payload = raw if isinstance(raw, (dict, list, str, int, float, bool, type(None))) else str(raw)
            else:
                error = str(result.result)[:2000]
        return TaskStatus(
            task_id=task_id,
            state=state,
            ready=ready,
            successful=successful,
            result=payload,
            error=error,
        )
    except Exception as exc:
        raise UpstreamServiceError(
            f"读取 Celery 任务状态失败：{type(exc).__name__}: {str(exc)[:400]}",
            status_code=502,
            code="task_backend_error",
        ) from exc
