"""Conversation, message history, regenerate, edit and export endpoints."""

from __future__ import annotations

import json
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.sse import SSE_HEADERS, sse_stream
from app.config import Settings
from app.database import get_db
from app.deps import get_chat_service, get_settings_dep
from app.models import Conversation, Message, Project, utcnow
from app.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationSummary,
    ConversationUpdate,
    EditMessageRequest,
    RegenerateRequest,
)
from app.services.chat_service import ChatService
from app.services.errors import NotFoundError, ValidationError

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


def _validate_project(db: Session, project_id: str | None, *, required: bool = False) -> Project | None:
    if not project_id:
        if required:
            raise ValidationError("请先选择一个本地文件夹作为项目，再开始对话")
        return None
    project = db.get(Project, project_id)
    if project is None:
        raise NotFoundError("项目不存在或已被删除")
    if required and not (project.folder_path or "").strip():
        raise ValidationError("当前项目尚未绑定本地文件夹，请重新选择文件夹")
    return project


@router.get("", response_model=list[ConversationSummary])
def list_conversations(
    q: str | None = Query(default=None, max_length=200),
    project_id: str | None = Query(default=None, max_length=64),
    archived: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=500),
    db: Session = Depends(get_db),
):
    stmt = select(Conversation).where(Conversation.archived.is_(archived))
    if project_id is not None:
        stmt = stmt.where(Conversation.project_id == (project_id or None))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Conversation.title.ilike(pattern),
                Conversation.id.in_(
                    select(Message.conversation_id).where(Message.content.ilike(pattern))
                ),
            )
        )
    stmt = stmt.order_by(Conversation.updated_at.desc()).limit(limit)
    return list(db.scalars(stmt).all())


@router.post("", response_model=ConversationDetail)
def create_conversation(
    payload: ConversationCreate,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
):
    _validate_project(db, payload.project_id, required=True)
    conversation = Conversation(
        title=payload.title or "新对话",
        model=payload.model,
        system_prompt=payload.system_prompt,
        temperature=payload.temperature,
        use_knowledge_base=(
            payload.use_knowledge_base
            if payload.use_knowledge_base is not None
            else settings.enable_local_kb_default
        ),
        enable_tools=payload.enable_tools,
        knowledge_base_id=payload.knowledge_base_id or "default",
        project_id=payload.project_id,
    )
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


@router.get("/{conversation_id}", response_model=ConversationDetail)
def get_conversation(conversation_id: str, db: Session = Depends(get_db)):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise NotFoundError("对话不存在或已被删除")
    return conversation


@router.patch("/{conversation_id}", response_model=ConversationDetail)
def update_conversation(
    conversation_id: str,
    payload: ConversationUpdate,
    db: Session = Depends(get_db),
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise NotFoundError("对话不存在或已被删除")
    data = payload.model_dump(exclude_unset=True)
    if "project_id" in data:
        _validate_project(db, data["project_id"])
    for key, value in data.items():
        if key == "title" and value is None:
            continue
        setattr(conversation, key, value)
    conversation.updated_at = utcnow()
    db.commit()
    db.refresh(conversation)
    return conversation


@router.delete("/{conversation_id}")
def delete_conversation(conversation_id: str, db: Session = Depends(get_db)):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise NotFoundError("对话不存在或已被删除")
    db.delete(conversation)
    db.commit()
    return {"ok": True, "conversation_id": conversation_id}


@router.get("/{conversation_id}/export")
def export_conversation(
    conversation_id: str,
    format: Literal["markdown", "json"] = Query(default="markdown"),
    db: Session = Depends(get_db),
):
    """Export a local conversation (observed ChatGPT client exposes share/export)."""

    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise NotFoundError("对话不存在或已被删除")
    messages = list(
        db.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
        ).all()
    )
    safe_title = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in conversation.title).strip()
    safe_title = (safe_title or "conversation")[:60]
    if format == "json":
        detail = ConversationDetail.model_validate(conversation)
        body = json.dumps(detail.model_dump(mode="json"), ensure_ascii=False, indent=2)
        media_type = "application/json; charset=utf-8"
        filename = f"{safe_title}.json"
    else:
        lines = [f"# {conversation.title}", ""]
        lines.append(f"- 模型：{conversation.model or '默认模型'}")
        lines.append(f"- 创建时间：{conversation.created_at.isoformat()}")
        lines.append("")
        for message in messages:
            if message.status not in {"completed", "stopped"} or not message.content.strip():
                continue
            author = {"user": "用户", "assistant": "助手"}.get(message.role, message.role)
            lines.extend([f"## {author}", "", message.content.strip(), ""])
            if message.citations:
                lines.append("参考资料：")
                for citation in message.citations:
                    lines.append(
                        f"- [{citation.get('index', '?')}] {citation.get('filename', '文档')}"
                        f"（相关度 {citation.get('score', 0)}）"
                    )
                lines.append("")
        body = "\n".join(lines).rstrip() + "\n"
        media_type = "text/markdown; charset=utf-8"
        filename = f"{safe_title}.md"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    return Response(content=body, media_type=media_type, headers=headers)


@router.post("/{conversation_id}/regenerate")
async def regenerate(
    conversation_id: str,
    payload: RegenerateRequest | None = None,
    service: ChatService = Depends(get_chat_service),
):
    ctx = await service.prepare_regenerate(conversation_id, payload or RegenerateRequest())
    return StreamingResponse(
        sse_stream(service.stream_turn(ctx)),
        media_type="text/event-stream; charset=utf-8",
        headers=SSE_HEADERS,
    )


@router.post("/{conversation_id}/messages/{message_id}/edit")
async def edit_message(
    conversation_id: str,
    message_id: str,
    payload: EditMessageRequest,
    service: ChatService = Depends(get_chat_service),
):
    ctx = await service.prepare_edit_message(conversation_id, message_id, payload)
    return StreamingResponse(
        sse_stream(service.stream_turn(ctx)),
        media_type="text/event-stream; charset=utf-8",
        headers=SSE_HEADERS,
    )
