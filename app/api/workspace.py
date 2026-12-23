"""Projects, long-term memories and global custom instructions (PostgreSQL)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Conversation, Memory, Project, UserPreference, utcnow
from app.schemas import (
    MemoryCreate,
    MemoryRead,
    MemoryUpdate,
    ProjectCreate,
    ProjectRead,
    ProjectUpdate,
    WorkspacePreferenceRead,
    WorkspacePreferenceUpdate,
)
from app.services.errors import AppServiceError, NotFoundError, UpstreamServiceError, ValidationError
from app.services.local_fs import normalize_existing_dir

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["workspace"])


def _db_error(action: str, exc: Exception):
    logger.exception("%s failed", action)
    return UpstreamServiceError(
        f"{action}失败：{type(exc).__name__}: {str(exc)[:300]}",
        status_code=503,
        code="database_error",
    )


def _memory_limit() -> int:
    # Memories are injected into every model call; keep the injection bounded.
    return 80


@router.get("/projects", response_model=list[ProjectRead])
def list_projects(db: Session = Depends(get_db)):
    try:
        projects = list(db.scalars(select(Project).order_by(Project.updated_at.desc())).all())
        counts = dict(
            db.execute(
                select(Conversation.project_id, func.count())
                .where(Conversation.project_id.is_not(None), Conversation.archived.is_(False))
                .group_by(Conversation.project_id)
            ).all()
        )
        return [
            ProjectRead.model_validate(project).model_copy(
                update={"conversation_count": int(counts.get(project.id, 0))}
            )
            for project in projects
        ]
    except SQLAlchemyError as exc:
        raise _db_error("读取项目列表", exc) from exc


@router.post("/projects", response_model=ProjectRead, status_code=201)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)):
    try:
        folder = normalize_existing_dir(payload.folder_path)
        folder_path = str(folder)
        existing = db.scalar(select(Project).where(Project.folder_path == folder_path))
        if existing is not None:
            count = int(
                db.scalar(
                    select(func.count()).select_from(Conversation).where(
                        Conversation.project_id == existing.id,
                        Conversation.archived.is_(False),
                    )
                )
                or 0
            )
            return ProjectRead.model_validate(existing).model_copy(update={"conversation_count": count})
        project = Project(
            name=(payload.name or folder.name or "未命名项目")[:160],
            description=payload.description.strip(),
            instructions=payload.instructions.strip(),
            color=payload.color,
            folder_path=folder_path,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        return ProjectRead.model_validate(project)
    except AppServiceError:
        db.rollback()
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("创建项目", exc) from exc


@router.patch("/projects/{project_id}", response_model=ProjectRead)
def update_project(project_id: str, payload: ProjectUpdate, db: Session = Depends(get_db)):
    try:
        project = db.get(Project, project_id)
        if project is None:
            raise NotFoundError("项目不存在或已被删除")
        data = payload.model_dump(exclude_unset=True)
        if "folder_path" in data and data["folder_path"]:
            folder = normalize_existing_dir(data["folder_path"])
            folder_path = str(folder)
            conflict = db.scalar(
                select(Project).where(Project.folder_path == folder_path, Project.id != project.id)
            )
            if conflict is not None:
                raise ValidationError("该文件夹已经绑定到其他项目")
            project.folder_path = folder_path
            data.pop("folder_path", None)
        for key, value in data.items():
            if value is not None:
                setattr(project, key, value.strip() if isinstance(value, str) else value)
        project.updated_at = utcnow()
        db.commit()
        db.refresh(project)
        count = int(
            db.scalar(
                select(func.count()).select_from(Conversation).where(Conversation.project_id == project.id)
            )
            or 0
        )
        return ProjectRead.model_validate(project).model_copy(update={"conversation_count": count})
    except AppServiceError:
        db.rollback()
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("更新项目", exc) from exc


@router.delete("/projects/{project_id}")
def delete_project(project_id: str, db: Session = Depends(get_db)):
    try:
        project = db.get(Project, project_id)
        if project is None:
            raise NotFoundError("项目不存在或已被删除")
        db.execute(
            update(Conversation)
            .where(Conversation.project_id == project_id)
            .values(project_id=None, updated_at=utcnow())
        )
        db.delete(project)
        db.commit()
        return {"ok": True, "project_id": project_id}
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("删除项目", exc) from exc


@router.get("/workspace/preferences", response_model=WorkspacePreferenceRead)
def get_preferences(db: Session = Depends(get_db)):
    try:
        preference = db.get(UserPreference, "default")
        if preference is None:
            preference = UserPreference(id="default")
            db.add(preference)
            db.commit()
            db.refresh(preference)
        return preference
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("读取工作区偏好", exc) from exc


@router.patch("/workspace/preferences", response_model=WorkspacePreferenceRead)
def update_preferences(payload: WorkspacePreferenceUpdate, db: Session = Depends(get_db)):
    try:
        preference = db.get(UserPreference, "default")
        if preference is None:
            preference = UserPreference(id="default")
            db.add(preference)
        for key, value in payload.model_dump(exclude_unset=True).items():
            if value is not None:
                setattr(preference, key, value.strip() if isinstance(value, str) else value)
        preference.updated_at = utcnow()
        db.commit()
        db.refresh(preference)
        return preference
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("更新工作区偏好", exc) from exc


@router.get("/memories", response_model=list[MemoryRead])
def list_memories(db: Session = Depends(get_db)):
    try:
        return list(db.scalars(select(Memory).order_by(Memory.updated_at.desc())).all())
    except SQLAlchemyError as exc:
        raise _db_error("读取记忆列表", exc) from exc


@router.post("/memories", response_model=MemoryRead, status_code=201)
def create_memory(payload: MemoryCreate, db: Session = Depends(get_db)):
    try:
        if payload.source_conversation_id and db.get(Conversation, payload.source_conversation_id) is None:
            raise NotFoundError("来源对话不存在")
        existing = db.scalar(
            select(Memory).where(func.lower(Memory.content) == payload.content.lower())
        )
        if existing is not None:
            existing.category = payload.category or existing.category
            existing.updated_at = utcnow()
            db.commit()
            db.refresh(existing)
            return existing
        count = int(db.scalar(select(func.count()).select_from(Memory)) or 0)
        if count >= 500:
            raise UpstreamServiceError("记忆数量已达上限，请先清理不再需要的记忆。", status_code=409, code="memory_limit")
        memory = Memory(
            content=payload.content,
            category=(payload.category or "preference").strip() or "preference",
            source_conversation_id=payload.source_conversation_id,
        )
        db.add(memory)
        db.commit()
        db.refresh(memory)
        return memory
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("保存记忆", exc) from exc


@router.patch("/memories/{memory_id}", response_model=MemoryRead)
def update_memory(memory_id: str, payload: MemoryUpdate, db: Session = Depends(get_db)):
    try:
        memory = db.get(Memory, memory_id)
        if memory is None:
            raise NotFoundError("记忆不存在或已被删除")
        for key, value in payload.model_dump(exclude_unset=True).items():
            if value is not None:
                setattr(memory, key, value.strip())
        memory.updated_at = utcnow()
        db.commit()
        db.refresh(memory)
        return memory
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("更新记忆", exc) from exc


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: str, db: Session = Depends(get_db)):
    try:
        memory = db.get(Memory, memory_id)
        if memory is None:
            raise NotFoundError("记忆不存在或已被删除")
        db.delete(memory)
        db.commit()
        return Response(status_code=204)
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error("删除记忆", exc) from exc
