"""Browse local folders so a directory can be bound as a project workspace."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query

from app.services.errors import AppServiceError, ValidationError
from app.services.local_fs import list_directory, list_roots, normalize_existing_dir

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/fs", tags=["filesystem"])


@router.get("/roots")
def filesystem_roots():
    try:
        return {"roots": list_roots()}
    except Exception as exc:
        logger.exception("Listing filesystem roots failed")
        raise ValidationError(f"读取本机目录入口失败：{type(exc).__name__}") from exc


@router.get("/list")
def filesystem_list(path: str = Query(..., min_length=1, max_length=2048)):
    try:
        return list_directory(path, directories_only=True)
    except AppServiceError:
        raise
    except Exception as exc:
        logger.exception("Listing directory failed")
        raise ValidationError(f"读取文件夹失败：{type(exc).__name__}: {str(exc)[:300]}") from exc


@router.get("/stat")
def filesystem_stat(path: str = Query(..., min_length=1, max_length=2048)):
    try:
        resolved = normalize_existing_dir(path)
        return {"path": str(resolved), "name": resolved.name or str(resolved), "is_dir": True}
    except AppServiceError:
        raise
    except Exception as exc:
        logger.exception("Statting directory failed")
        raise ValidationError(f"校验文件夹失败：{type(exc).__name__}: {str(exc)[:300]}") from exc
