"""Pydantic request/response contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ModelInfo(BaseModel):
    id: str
    owned_by: str | None = None
    created: int | None = None


class MessageRead(ORMModel):
    id: str
    conversation_id: str
    role: str
    content: str
    status: str
    model: str | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
    finish_reason: str | None = None
    error: str | None = None
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime

    @field_validator("attachments", mode="before")
    @classmethod
    def _empty_attachments(cls, value):
        return value or []


class ConversationSummary(ORMModel):
    id: str
    title: str
    model: str | None = None
    use_knowledge_base: bool
    enable_tools: bool
    project_id: str | None = None
    archived: bool = False
    created_at: datetime
    updated_at: datetime


class ConversationDetail(ConversationSummary):
    system_prompt: str | None = None
    temperature: float | None = None
    knowledge_base_id: str = "default"
    messages: list[MessageRead] = Field(default_factory=list)


class ConversationCreate(BaseModel):
    title: str | None = None
    model: str | None = None
    system_prompt: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    use_knowledge_base: bool | None = None
    enable_tools: bool = True
    knowledge_base_id: str = "default"
    project_id: str | None = None


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    model: str | None = None
    system_prompt: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    use_knowledge_base: bool | None = None
    enable_tools: bool | None = None
    project_id: str | None = None
    archived: bool | None = None


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    message: str = ""
    model: str | None = None
    system_prompt: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    use_knowledge_base: bool | None = None
    enable_tools: bool = True
    knowledge_base_id: str = "default"
    max_tokens: int | None = Field(default=None, ge=1, le=32768)
    project_id: str | None = None
    attachment_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _require_text_or_images(self):
        self.message = (self.message or "").strip()
        self.attachment_ids = [item.strip() for item in self.attachment_ids if str(item).strip()]
        if not self.message and not self.attachment_ids:
            raise ValueError("消息不能为空")
        return self


class RegenerateRequest(BaseModel):
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    use_knowledge_base: bool | None = None
    enable_tools: bool | None = None
    max_tokens: int | None = Field(default=None, ge=1, le=32768)


class EditMessageRequest(BaseModel):
    content: str = Field(min_length=1)
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    use_knowledge_base: bool | None = None
    enable_tools: bool | None = None
    max_tokens: int | None = Field(default=None, ge=1, le=32768)

    @field_validator("content")
    @classmethod
    def _non_blank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("消息不能为空")
        return value


class ProjectCreate(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    description: str = Field(default="", max_length=4000)
    instructions: str = Field(default="", max_length=16000)
    color: str = Field(default="#0d9488", max_length=24)
    folder_path: str = Field(min_length=1, max_length=2048)

    @field_validator("name")
    @classmethod
    def _strip_project_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("folder_path")
    @classmethod
    def _non_blank_folder(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请选择一个本地文件夹作为项目")
        return value.strip()


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    instructions: str | None = Field(default=None, max_length=16000)
    color: str | None = Field(default=None, max_length=24)
    folder_path: str | None = Field(default=None, min_length=1, max_length=2048)


class ProjectRead(ORMModel):
    id: str
    name: str
    description: str
    instructions: str
    color: str
    folder_path: str | None = None
    conversation_count: int = 0
    created_at: datetime
    updated_at: datetime


class MemoryCreate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    category: str = Field(default="preference", max_length=40)
    source_conversation_id: str | None = None

    @field_validator("content")
    @classmethod
    def _non_blank_memory(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("记忆内容不能为空")
        return value.strip()


class MemoryUpdate(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    category: str | None = Field(default=None, max_length=40)


class MemoryRead(ORMModel):
    id: str
    content: str
    category: str
    source_conversation_id: str | None = None
    created_at: datetime
    updated_at: datetime


class WorkspacePreferenceRead(ORMModel):
    id: str
    nickname: str
    occupation: str
    custom_instructions: str
    response_style: str
    memory_enabled: bool
    updated_at: datetime


class WorkspacePreferenceUpdate(BaseModel):
    nickname: str | None = Field(default=None, max_length=120)
    occupation: str | None = Field(default=None, max_length=160)
    custom_instructions: str | None = Field(default=None, max_length=16000)
    response_style: Literal["concise", "balanced", "detailed"] | None = None
    memory_enabled: bool | None = None


class DocumentRead(ORMModel):
    id: str
    knowledge_base_id: str
    filename: str
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: str
    stage: str
    progress: int
    task_id: str | None = None
    error: str | None = None
    chunk_count: int
    entity_count: int
    relation_count: int
    created_at: datetime
    updated_at: datetime


class TaskStatus(BaseModel):
    task_id: str
    state: str
    ready: bool = False
    successful: bool | None = None
    result: Any = None
    error: str | None = None


class KnowledgeQueryRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=50)
    use_rerank: bool = True
    knowledge_base_id: str = "default"
    score_threshold: float | None = None


class KnowledgeHit(BaseModel):
    chunk_id: str
    document_id: str
    filename: str = ""
    content: str
    score: float
    score_type: str = "vector"
    chunk_index: int | None = None
    page_start: int | None = None
    page_end: int | None = None
    knowledge_base_id: str = "default"


class KnowledgeQueryResponse(BaseModel):
    query: str
    hits: list[KnowledgeHit]
    reranked: bool
    total: int


class KnowledgeStats(BaseModel):
    knowledge_base_id: str = "default"
    documents: int = 0
    completed_documents: int = 0
    processing_documents: int = 0
    failed_documents: int = 0
    chunks: int = 0
    entities: int = 0
    relations: int = 0
    vector_collection: str = "documents"
    vector_dimension: int = 1024


class ToolInfo(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]
    enabled: bool = True


class HealthComponent(BaseModel):
    ok: bool
    detail: str = ""


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    app: str
    version: str
    components: dict[str, HealthComponent]
    configuration: dict[str, Any] = Field(default_factory=dict)
