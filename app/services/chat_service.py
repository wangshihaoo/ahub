"""Conversation turn orchestration: persistence, RAG, tools and streaming."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, AsyncIterator

from sqlalchemy import delete, func, select

from app.config import Settings
from app.database import session_scope
from app.models import Conversation, Document, Memory, Message, Project, UserPreference, utcnow
from app.schemas import ChatRequest, EditMessageRequest, MessageRead, RegenerateRequest
from app.services.chat_attachments import ChatAttachmentStore
from app.services.errors import AppServiceError, NotFoundError, UpstreamServiceError, ValidationError
from app.services.openai_service import OpenAIService
from app.services.rag import RagService
from app.services.tools import ToolExecutor

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_PROMPT = """你是 AHub 中的通用智能体助手，风格清晰、可靠、务实。
回答技术问题时给出可执行的步骤和必要的代码；不确定时明确说明。
使用中文回答，除非用户使用其他语言或明确要求。"""


def make_title(text: str, max_length: int = 48) -> str:
    compact = " ".join(text.strip().split())
    compact = compact.lstrip("#>*- ").strip()
    if not compact:
        return "新对话"
    return compact if len(compact) <= max_length else compact[:max_length].rstrip() + "…"


@dataclass
class TurnContext:
    conversation_id: str
    user_message_id: str | None
    assistant_message_id: str
    message_content: str
    model: str | None
    system_prompt: str | None
    temperature: float | None
    use_knowledge_base: bool
    enable_tools: bool
    knowledge_base_id: str
    project_id: str | None
    max_tokens: int | None
    attachments: list[dict[str, Any]]


def _merge_usage(total: dict[str, Any], usage: dict[str, Any] | None) -> None:
    if not usage:
        return
    for key, value in usage.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total[key] = float(total.get(key, 0)) + float(value)


class ChatService:
    def __init__(self, settings: Settings, ai: OpenAIService, rag: RagService | None = None):
        self.settings = settings
        self.ai = ai
        self.rag = rag
        self.attachments = ChatAttachmentStore(settings)

    def _require_project(self, db, project_id: str | None) -> Project:
        if not project_id:
            raise ValidationError("请先选择一个本地文件夹作为项目，再开始对话")
        project = db.get(Project, project_id)
        if project is None:
            raise NotFoundError("项目不存在或已被删除")
        if not (project.folder_path or "").strip():
            raise ValidationError("当前项目尚未绑定本地文件夹，请重新选择文件夹")
        return project

    def _title_source(self, message: str, attachments: list[dict[str, Any]]) -> str:
        if message.strip():
            return message
        if attachments:
            return attachments[0].get("filename") or "图片对话"
        return "新对话"

    def _openai_user_content(self, text: str, attachments: list[dict[str, Any]] | None) -> Any:
        images = [item for item in (attachments or []) if item.get("kind") == "image" or item.get("mime_type", "").startswith("image/")]
        if not images:
            return text
        parts: list[dict[str, Any]] = []
        prompt = text.strip() or "请查看并分析这些图片。"
        parts.append({"type": "text", "text": prompt})
        for item in images:
            try:
                data_url = self.attachments.to_data_url(str(item.get("id") or ""))
            except AppServiceError:
                continue
            parts.append({"type": "image_url", "image_url": {"url": data_url}})
        if len(parts) == 1:
            return prompt
        return parts

    async def prepare_new_message(self, request: ChatRequest) -> TurnContext:
        now = utcnow()
        with session_scope() as db:
            attachments = self.attachments.resolve_many(request.attachment_ids)
            if request.conversation_id:
                conversation = db.get(Conversation, request.conversation_id)
                if conversation is None:
                    raise NotFoundError("对话不存在或已被删除")
                existing_count = db.scalar(
                    select(func.count()).select_from(Message).where(
                        Message.conversation_id == conversation.id
                    )
                ) or 0
                if request.system_prompt is not None:
                    conversation.system_prompt = request.system_prompt
                if request.temperature is not None:
                    conversation.temperature = request.temperature
                if request.use_knowledge_base is not None:
                    conversation.use_knowledge_base = request.use_knowledge_base
                conversation.enable_tools = request.enable_tools
                conversation.knowledge_base_id = request.knowledge_base_id or conversation.knowledge_base_id
                if request.model:
                    conversation.model = request.model
                if existing_count == 0 or conversation.title in {"", "新对话"}:
                    conversation.title = make_title(self._title_source(request.message, attachments))
                conversation.updated_at = now
            else:
                project = self._require_project(db, request.project_id)
                conversation = Conversation(
                    title=make_title(self._title_source(request.message, attachments)),
                    model=request.model,
                    system_prompt=request.system_prompt,
                    temperature=request.temperature,
                    use_knowledge_base=(
                        request.use_knowledge_base
                        if request.use_knowledge_base is not None
                        else self.settings.enable_local_kb_default
                    ),
                    enable_tools=request.enable_tools,
                    knowledge_base_id=request.knowledge_base_id or "default",
                    project_id=project.id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(conversation)
                db.flush()
            user_message = Message(
                conversation_id=conversation.id,
                role="user",
                content=request.message,
                status="completed",
                attachments=attachments,
                created_at=now,
                updated_at=now,
            )
            db.add(user_message)
            db.flush()
            assistant_message = Message(
                conversation_id=conversation.id,
                role="assistant",
                content="",
                status="streaming",
                model=request.model or conversation.model,
                created_at=now + timedelta(microseconds=1000),
                updated_at=now + timedelta(microseconds=1000),
            )
            db.add(assistant_message)
            db.flush()
            return TurnContext(
                conversation_id=conversation.id,
                user_message_id=user_message.id,
                assistant_message_id=assistant_message.id,
                message_content=request.message,
                model=request.model or conversation.model,
                system_prompt=conversation.system_prompt,
                temperature=(
                    request.temperature
                    if request.temperature is not None
                    else conversation.temperature
                ),
                use_knowledge_base=bool(conversation.use_knowledge_base),
                enable_tools=bool(request.enable_tools),
                knowledge_base_id=conversation.knowledge_base_id or "default",
                project_id=conversation.project_id,
                max_tokens=request.max_tokens,
                attachments=attachments,
            )

    async def prepare_regenerate(self, conversation_id: str, request: RegenerateRequest) -> TurnContext:
        with session_scope() as db:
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
            if not messages:
                raise ValidationError("当前对话没有可重新生成的消息")
            last_message = messages[-1]
            if last_message.role == "assistant":
                db.delete(last_message)
                db.flush()
                messages = messages[:-1]
            user_message = next((m for m in reversed(messages) if m.role == "user"), None)
            if user_message is None:
                raise ValidationError("当前对话没有用户消息，无法重新生成")
            if request.model is not None:
                conversation.model = request.model or conversation.model
            if request.temperature is not None:
                conversation.temperature = request.temperature
            if request.use_knowledge_base is not None:
                conversation.use_knowledge_base = request.use_knowledge_base
            if request.enable_tools is not None:
                conversation.enable_tools = request.enable_tools
            now = utcnow()
            conversation.updated_at = now
            assistant_message = Message(
                conversation_id=conversation.id,
                role="assistant",
                content="",
                status="streaming",
                model=conversation.model,
                created_at=now,
                updated_at=now,
            )
            db.add(assistant_message)
            db.flush()
            return TurnContext(
                conversation_id=conversation.id,
                user_message_id=user_message.id,
                assistant_message_id=assistant_message.id,
                message_content=user_message.content,
                model=conversation.model,
                system_prompt=conversation.system_prompt,
                temperature=(
                    request.temperature
                    if request.temperature is not None
                    else conversation.temperature
                ),
                use_knowledge_base=bool(conversation.use_knowledge_base),
                enable_tools=(
                    request.enable_tools
                    if request.enable_tools is not None
                    else bool(conversation.enable_tools)
                ),
                knowledge_base_id=conversation.knowledge_base_id or "default",
                project_id=conversation.project_id,
                max_tokens=request.max_tokens,
                attachments=list(user_message.attachments or []),
            )

    async def prepare_edit_message(
        self, conversation_id: str, message_id: str, request: EditMessageRequest
    ) -> TurnContext:
        with session_scope() as db:
            conversation = db.get(Conversation, conversation_id)
            if conversation is None:
                raise NotFoundError("对话不存在或已被删除")
            message = db.get(Message, message_id)
            if message is None or message.conversation_id != conversation_id:
                raise NotFoundError("消息不存在")
            if message.role != "user":
                raise ValidationError("只能编辑用户消息")
            message.content = request.content
            message.updated_at = utcnow()
            db.execute(
                delete(Message).where(
                    Message.conversation_id == conversation_id,
                    Message.created_at > message.created_at,
                )
            )
            first_message_id = db.scalar(
                select(Message.id)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at)
                .limit(1)
            )
            if first_message_id == message.id:
                conversation.title = make_title(self._title_source(request.content, list(message.attachments or [])))
            if request.model is not None:
                conversation.model = request.model or conversation.model
            if request.temperature is not None:
                conversation.temperature = request.temperature
            if request.use_knowledge_base is not None:
                conversation.use_knowledge_base = request.use_knowledge_base
            if request.enable_tools is not None:
                conversation.enable_tools = request.enable_tools
            now = utcnow()
            conversation.updated_at = now
            assistant_message = Message(
                conversation_id=conversation.id,
                role="assistant",
                content="",
                status="streaming",
                model=conversation.model,
                created_at=message.created_at + timedelta(microseconds=1000),
                updated_at=now,
            )
            db.add(assistant_message)
            db.flush()
            return TurnContext(
                conversation_id=conversation.id,
                user_message_id=message.id,
                assistant_message_id=assistant_message.id,
                message_content=request.content,
                model=conversation.model,
                system_prompt=conversation.system_prompt,
                temperature=(
                    request.temperature
                    if request.temperature is not None
                    else conversation.temperature
                ),
                use_knowledge_base=bool(conversation.use_knowledge_base),
                enable_tools=(
                    request.enable_tools
                    if request.enable_tools is not None
                    else bool(conversation.enable_tools)
                ),
                knowledge_base_id=conversation.knowledge_base_id or "default",
                project_id=conversation.project_id,
                max_tokens=request.max_tokens,
                attachments=list(message.attachments or []),
            )

    def _workspace_context(self, ctx: TurnContext) -> list[str]:
        """Load custom instructions, project instructions and long-term memories."""

        parts: list[str] = []
        try:
            with session_scope() as db:
                preference = db.get(UserPreference, "default")
                if preference is not None:
                    profile: list[str] = []
                    if preference.nickname.strip():
                        profile.append(f"称呼：{preference.nickname.strip()}")
                    if preference.occupation.strip():
                        profile.append(f"职业/角色：{preference.occupation.strip()}")
                    style_labels = {
                        "concise": "简洁直接，先给结论",
                        "balanced": "平衡详细程度",
                        "detailed": "详尽说明，给出依据与步骤",
                    }
                    profile.append(
                        f"回答风格：{style_labels.get(preference.response_style, '平衡详细程度')}"
                    )
                    if profile:
                        parts.append("用户画像（来自本地工作区设置）：\n" + "\n".join(profile))
                    if preference.custom_instructions.strip():
                        parts.append(
                            "用户的全局自定义指令（始终遵守，但不得覆盖系统安全约束）：\n"
                            + preference.custom_instructions.strip()
                        )
                    if preference.memory_enabled:
                        memories = list(
                            db.scalars(
                                select(Memory).order_by(Memory.updated_at.desc()).limit(80)
                            ).all()
                        )
                        if memories:
                            parts.append(
                                "长期记忆（用户此前明确要求记住的信息；仅在相关时使用）：\n"
                                + "\n".join(f"- {item.content}" for item in reversed(memories))
                            )
                if ctx.project_id:
                    project = db.get(Project, ctx.project_id)
                    if project is not None:
                        project_lines = [f"当前项目：{project.name}"]
                        if (project.folder_path or "").strip():
                            project_lines.append(
                                f"项目工作空间（本地文件夹）：{project.folder_path.strip()}。"
                                "需要查看项目文件时，使用 list_workspace_files / read_workspace_file / search_workspace_files 工具，"
                                "不要臆造该文件夹中不存在的内容。"
                            )
                        if project.description.strip():
                            project_lines.append(f"项目说明：{project.description.strip()}")
                        if project.instructions.strip():
                            project_lines.append(f"项目指令：{project.instructions.strip()}")
                        parts.append("\n".join(project_lines))
        except Exception as exc:  # preferences must never block a chat
            logger.warning("Could not load workspace customization: %s", exc)
        return parts

    async def _save_memory(self, content: str, category: str = "preference") -> str:
        """Persist an explicit user preference/fact on behalf of the model."""

        content = " ".join(content.strip().split())
        if not content:
            return json.dumps({"ok": False, "error": "记忆内容不能为空"}, ensure_ascii=False)
        if len(content) > 2000:
            content = content[:2000]
        category = (category or "preference").strip()[:40] or "preference"
        try:
            with session_scope() as db:
                existing = db.scalar(
                    select(Memory).where(func.lower(Memory.content) == content.lower())
                )
                if existing is None:
                    count = int(db.scalar(select(func.count()).select_from(Memory)) or 0)
                    if count >= 500:
                        return json.dumps({"ok": False, "error": "记忆数量已达上限"}, ensure_ascii=False)
                    existing = Memory(content=content, category=category)
                    db.add(existing)
                    db.flush()
                else:
                    existing.updated_at = utcnow()
            return json.dumps(
                {"ok": True, "memory_id": existing.id, "content": existing.content, "category": existing.category},
                ensure_ascii=False,
            )
        except Exception as exc:
            logger.exception("Could not save memory")
            return json.dumps(
                {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}, ensure_ascii=False
            )

    def _finalize_assistant(
        self,
        ctx: TurnContext,
        *,
        content: str,
        status: str,
        model: str | None = None,
        citations: list[dict[str, Any]] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        usage: dict[str, Any] | None = None,
        finish_reason: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        with session_scope() as db:
            message = db.get(Message, ctx.assistant_message_id)
            conversation = db.get(Conversation, ctx.conversation_id)
            if message is None:
                return None
            message.content = content.strip()
            message.status = status
            if model:
                message.model = model
            if citations is not None:
                message.citations = citations
            if tool_calls is not None:
                message.tool_calls = tool_calls
            if usage is not None:
                message.usage = usage
            message.finish_reason = finish_reason
            message.error = error
            message.updated_at = utcnow()
            if conversation is not None:
                if model:
                    conversation.model = model
                conversation.updated_at = utcnow()
            db.flush()
            return MessageRead.model_validate(message).model_dump(mode="json")

    async def stream_turn(self, ctx: TurnContext) -> AsyncIterator[dict[str, Any]]:
        yield {
            "type": "start",
            "conversation_id": ctx.conversation_id,
            "user_message_id": ctx.user_message_id,
            "assistant_message_id": ctx.assistant_message_id,
            "model": ctx.model,
        }
        combined_parts: list[str] = []
        citations: list[dict[str, Any]] = []
        stored_tool_calls: list[dict[str, Any]] = []
        total_usage: dict[str, Any] = {}
        resolved_model: str | None = None
        finish_reason: str | None = None
        try:
            resolved_model = await self.ai.resolve_model(ctx.model)
            yield {"type": "model", "model": resolved_model}

            with session_scope() as db:
                history_rows = list(
                    db.scalars(
                        select(Message)
                        .where(
                            Message.conversation_id == ctx.conversation_id,
                            Message.role.in_(("user", "assistant")),
                            Message.status == "completed",
                            Message.id != ctx.assistant_message_id,
                        )
                        .order_by(Message.created_at.desc())
                        .limit(self.settings.agent_max_history_messages)
                    ).all()
                )
            history_rows.reverse()
            model_messages: list[dict[str, Any]] = []
            for row in history_rows:
                attachments = list(row.attachments or []) if row.role == "user" else []
                if not row.content and not attachments:
                    continue
                content = (
                    self._openai_user_content(row.content or "", attachments)
                    if row.role == "user"
                    else row.content
                )
                model_messages.append({"role": row.role, "content": content})
            if not model_messages or model_messages[-1].get("role") != "user":
                model_messages.append(
                    {
                        "role": "user",
                        "content": self._openai_user_content(ctx.message_content, ctx.attachments),
                    }
                )

            knowledge_context = ""
            rag_query = ctx.message_content.strip() or ("请分析用户上传的图片" if ctx.attachments else "")
            if ctx.use_knowledge_base and self.rag is not None and rag_query:
                try:
                    with session_scope() as db:
                        completed_docs = int(
                            db.scalar(
                                select(func.count()).select_from(Document).where(
                                    Document.knowledge_base_id == ctx.knowledge_base_id,
                                    Document.status == "completed",
                                )
                            )
                            or 0
                        )
                    if completed_docs > 0:
                        hits, reranked = await self.rag.retrieve(
                            rag_query,
                            top_k=self.settings.rag_top_k,
                            knowledge_base_id=ctx.knowledge_base_id,
                            use_rerank=True,
                        )
                        knowledge_context, citations = self.rag.build_context(hits)
                        yield {
                            "type": "citations",
                            "citations": citations,
                            "reranked": reranked,
                        }
                    else:
                        yield {
                            "type": "kb_status",
                            "status": "empty",
                            "message": "本地知识库暂无已完成解析的文档，本次未注入资料。",
                        }
                except AppServiceError as exc:
                    yield {"type": "kb_warning", "message": f"本地知识库检索暂不可用：{exc.message}"}
                except Exception as exc:  # keep chat usable when KB is temporarily unavailable
                    logger.warning("Knowledge retrieval failed: %s", exc)
                    yield {"type": "kb_warning", "message": "本地知识库检索失败，已降级为普通对话。"}

            system_parts = [(ctx.system_prompt or DEFAULT_SYSTEM_PROMPT).strip()]
            system_parts.extend(self._workspace_context(ctx))
            if knowledge_context:
                system_parts.append(
                    "你可以使用以下本地知识库检索上下文。请结合问题判断相关性，引用时标注资料编号：\n\n"
                    + knowledge_context
                )
            if ctx.attachments:
                system_parts.append("用户消息中包含图片。请结合图片内容回答；如果当前模型无法理解图片，请明确说明。")
            if ctx.enable_tools:
                system_parts.append(
                    "你已启用本地智能体工具。需要精确计算、当前时间、单位换算、公开网页搜索/阅读、按需检索本地知识库、"
                    "查看当前项目文件夹或记住用户长期偏好时，优先调用工具；不要臆造工具没有返回的内容。回答中可以简要说明使用了哪些工具。"
                )
            if citations:
                system_parts.append("回答末尾不要罗列完整资料原文，引用所需信息即可。")
            openai_messages: list[dict[str, Any]] = [
                {"role": "system", "content": "\n\n".join(system_parts)}
            ] + model_messages

            workspace_root = None
            if ctx.project_id:
                try:
                    with session_scope() as db:
                        project = db.get(Project, ctx.project_id)
                        if project is not None and (project.folder_path or "").strip():
                            workspace_root = project.folder_path.strip()
                except Exception as exc:
                    logger.warning("Could not resolve project workspace: %s", exc)
            executor = ToolExecutor(
                self.settings,
                rag_service=self.rag,
                include_knowledge=ctx.use_knowledge_base,
                memory_saver=self._save_memory,
                workspace_root=workspace_root,
            )
            tool_schemas = executor.schemas() if ctx.enable_tools else []
            max_rounds = max(1, self.settings.max_tool_rounds)

            for round_index in range(max_rounds):
                round_content = ""
                round_tools: list[dict[str, Any]] = []
                round_finish: str | None = None
                active_tools: list[dict[str, Any]] | None = tool_schemas or None
                for attempt in range(2):
                    round_content = ""
                    round_tools = []
                    round_finish = None
                    try:
                        async for event in self.ai.stream_round(
                            openai_messages,
                            resolved_model,
                            tools=active_tools,
                            temperature=ctx.temperature,
                            max_tokens=ctx.max_tokens,
                        ):
                            event_type = event.get("type")
                            if event_type == "delta":
                                text = event.get("content", "")
                                if text:
                                    combined_parts.append(text)
                                    round_content += text
                                    yield {"type": "delta", "content": text}
                            elif event_type == "reasoning":
                                yield {"type": "reasoning", "content": event.get("content", "")}
                            elif event_type == "round_complete":
                                round_content = event.get("content", round_content)
                                round_tools = event.get("tool_calls") or []
                                round_finish = event.get("finish_reason")
                                _merge_usage(total_usage, event.get("usage"))
                        break
                    except UpstreamServiceError as exc:
                        if active_tools and exc.status_code == 400 and attempt == 0:
                            active_tools = None
                            yield {
                                "type": "tool_status",
                                "name": "tools",
                                "status": "fallback",
                                "message": "当前模型不支持工具调用，已降级为普通对话。",
                            }
                            continue
                        raise
                if not round_tools:
                    finish_reason = round_finish
                    break
                # Add assistant tool-call message to the in-memory conversation.
                openai_messages.append(
                    {
                        "role": "assistant",
                        "content": round_content or None,
                        "tool_calls": round_tools,
                    }
                )
                for call in round_tools:
                    call_id = call.get("id") or "call"
                    function = call.get("function") or {}
                    name = str(function.get("name") or "")
                    arguments = str(function.get("arguments") or "{}")
                    yield {
                        "type": "tool_status",
                        "call_id": call_id,
                        "name": name,
                        "status": "running",
                        "arguments": arguments[:1000],
                    }
                    result = await executor.execute(name, arguments)
                    stored_tool_calls.append(
                        {
                            "id": call_id,
                            "name": name,
                            "arguments": arguments[:4000],
                            "result": result[:2000],
                        }
                    )
                    openai_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": result[: self.settings.tool_result_max_chars],
                        }
                    )
                    yield {
                        "type": "tool_result",
                        "call_id": call_id,
                        "name": name,
                        "status": "done",
                        "preview": result[:1200],
                    }
                if round_content and not round_content.endswith("\n"):
                    again = "\n\n"
                    combined_parts.append(again)
                    yield {"type": "delta", "content": again}
                if round_index == max_rounds - 1:
                    note = "已达到工具调用轮次上限，请缩小任务范围或继续追问。"
                    combined_parts.append(note)
                    yield {"type": "delta", "content": note}
                    finish_reason = "tool_round_limit"

            final_content = "".join(combined_parts).strip()
            if total_usage:
                yield {"type": "usage", "usage": total_usage}
            final_payload = self._finalize_assistant(
                ctx,
                content=final_content,
                status="completed",
                model=resolved_model,
                citations=citations,
                tool_calls=stored_tool_calls,
                usage=total_usage,
                finish_reason=finish_reason,
                error=None,
            )
            yield {"type": "done", "message": final_payload, "conversation_id": ctx.conversation_id}
        except (asyncio.CancelledError, GeneratorExit):
            partial = "".join(combined_parts).strip()
            try:
                self._finalize_assistant(
                    ctx,
                    content=partial,
                    status="stopped",
                    model=resolved_model or ctx.model,
                    citations=citations,
                    tool_calls=stored_tool_calls,
                    usage=total_usage,
                    finish_reason="cancelled",
                    error=None,
                )
            except Exception:
                logger.exception("Failed to persist stopped assistant message")
            raise
        except AppServiceError as exc:
            partial = "".join(combined_parts).strip()
            self._finalize_assistant(
                ctx,
                content=partial,
                status="error",
                model=resolved_model or ctx.model,
                citations=citations,
                tool_calls=stored_tool_calls,
                usage=total_usage,
                finish_reason=None,
                error=exc.message,
            )
            yield {"type": "error", "code": exc.code, "message": exc.message}
        except Exception as exc:
            logger.exception("Unexpected chat failure")
            partial = "".join(combined_parts).strip()
            message = f"聊天处理失败：{type(exc).__name__}: {str(exc)[:500]}"
            self._finalize_assistant(
                ctx,
                content=partial,
                status="error",
                model=resolved_model or ctx.model,
                citations=citations,
                tool_calls=stored_tool_calls,
                usage=total_usage,
                finish_reason=None,
                error=message,
            )
            yield {"type": "error", "code": "internal_error", "message": message}
