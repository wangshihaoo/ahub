"""Knowledge-base documents, retrieval, graph stats and lifecycle endpoints."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from urllib.parse import quote

import anyio
from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import get_db
from app.deps import (
    get_graph_store,
    get_object_storage,
    get_rag_service,
    get_settings_dep,
    get_vector_store,
)
from app.models import Document, DocumentChunk, KnowledgeBase, utcnow
from app.schemas import (
    DocumentRead,
    KnowledgeHit,
    KnowledgeQueryRequest,
    KnowledgeQueryResponse,
    KnowledgeStats,
)
from app.services.document_processing import SUPPORTED_EXTENSIONS
from app.services.errors import AppServiceError, NotFoundError, UpstreamServiceError, ValidationError
from app.services.graph_store import GraphStore
from app.services.rag import RagService
from app.services.storage import ObjectStorage
from app.services.vector_store import MilvusVectorStore
from app.tasks.ingest import enqueue_ingest

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


def _ensure_kb(db: Session, kb_id: str, settings: Settings) -> KnowledgeBase:
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        if kb_id != "default":
            raise NotFoundError("知识库不存在")
        kb = KnowledgeBase(
            id="default",
            name="本地知识库",
            description="默认启用的本地知识库（PostgreSQL + Milvus + Neo4j + MinIO + Redis/Celery）",
            embedding_model=settings.bailian_embedding_model,
            embedding_dim=settings.bailian_embedding_dimensions,
            is_default=True,
        )
        db.add(kb)
        db.flush()
    return kb


def _safe_filename(filename: str | None) -> str:
    candidate = (filename or "upload.txt").replace("\\", "/").split("/")[-1].strip()
    candidate = candidate.replace("\x00", "")
    return candidate[:240] or "upload.txt"


@router.get("/stats", response_model=KnowledgeStats)
def knowledge_stats(
    knowledge_base_id: str = Query(default="default"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    graph_store: GraphStore = Depends(get_graph_store),
):
    rows = db.execute(
        select(Document.status, func.count())
        .where(Document.knowledge_base_id == knowledge_base_id)
        .group_by(Document.status)
    ).all()
    status_counts = {str(status): int(count) for status, count in rows}
    chunk_count = int(
        db.scalar(
            select(func.count())
            .select_from(DocumentChunk)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(Document.knowledge_base_id == knowledge_base_id)
        )
        or 0
    )
    entities = relations = 0
    try:
        graph_stats = graph_store.stats(knowledge_base_id)
        entities = graph_stats.get("entities", 0)
        relations = graph_stats.get("relations", 0)
    except AppServiceError as exc:
        logger.warning("Graph stats unavailable: %s", exc.message)
    return KnowledgeStats(
        knowledge_base_id=knowledge_base_id,
        documents=sum(status_counts.values()),
        completed_documents=status_counts.get("completed", 0),
        processing_documents=status_counts.get("processing", 0) + status_counts.get("queued", 0),
        failed_documents=status_counts.get("failed", 0),
        chunks=chunk_count,
        entities=entities,
        relations=relations,
        vector_collection=settings.milvus_collection_name,
        vector_dimension=settings.milvus_vector_dim,
    )


@router.post("/query", response_model=KnowledgeQueryResponse)
async def query_knowledge(payload: KnowledgeQueryRequest, rag: RagService = Depends(get_rag_service)):
    hits, reranked = await rag.retrieve(
        payload.query,
        top_k=payload.top_k,
        knowledge_base_id=payload.knowledge_base_id,
        use_rerank=payload.use_rerank,
        score_threshold=payload.score_threshold,
    )
    return KnowledgeQueryResponse(
        query=payload.query,
        hits=[KnowledgeHit(**hit) for hit in hits],
        reranked=reranked,
        total=len(hits),
    )


@router.get("/documents", response_model=list[DocumentRead])
def list_documents(
    knowledge_base_id: str = Query(default="default"),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
):
    docs = db.scalars(
        select(Document)
        .where(Document.knowledge_base_id == knowledge_base_id)
        .order_by(Document.created_at.desc())
        .limit(limit)
    ).all()
    return list(docs)


@router.post("/documents", response_model=DocumentRead)
async def upload_document(
    file: UploadFile = File(...),
    knowledge_base_id: str = Form(default="default"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    storage: ObjectStorage = Depends(get_object_storage),
):
    raw = await file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise AppServiceError(
            f"文件超过上限 {settings.max_upload_bytes // (1024 * 1024)} MB",
            status_code=413,
            code="file_too_large",
        )
    if not raw:
        raise ValidationError("上传文件为空")
    original_name = file.filename or "upload.txt"
    safe_name = _safe_filename(original_name)
    suffix = Path(safe_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValidationError(
            f"不支持的文件类型 {suffix or '(无扩展名)'}。支持：{', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
    _ensure_kb(db, knowledge_base_id, settings)
    mime_type = (file.content_type or "application/octet-stream")[:180]
    sha256 = hashlib.sha256(raw).hexdigest()
    doc = Document(
        knowledge_base_id=knowledge_base_id,
        filename=safe_name,
        original_filename=original_name[:512],
        mime_type=mime_type,
        size_bytes=len(raw),
        sha256=sha256,
        status="queued",
        stage="queued",
        meta={},
    )
    db.add(doc)
    db.flush()
    object_key = f"{knowledge_base_id}/{doc.id}/{safe_name}"
    doc.object_key = object_key
    try:
        await anyio.to_thread.run_sync(lambda: storage.put_bytes(object_key, raw, mime_type))
        db.commit()
        db.refresh(doc)
    except Exception:
        db.rollback()
        raise

    try:
        task_id = await anyio.to_thread.run_sync(enqueue_ingest, doc.id)
        if settings.celery_task_always_eager:
            db.expire_all()
            db.refresh(doc)
        else:
            doc.task_id = task_id
            db.commit()
            db.refresh(doc)
    except Exception as exc:
        db.expire_all()
        existing = db.get(Document, doc.id)
        if existing is not None:
            if existing.status != "failed":
                existing.status = "failed"
                existing.stage = "failed"
                existing.error = f"Celery 任务入队/执行失败：{type(exc).__name__}: {str(exc)[:800]}"
                existing.updated_at = utcnow()
                db.commit()
            doc = existing
        if isinstance(exc, AppServiceError):
            raise
        raise UpstreamServiceError(
            f"文档已保存到 MinIO，但 Celery 任务入队失败：{type(exc).__name__}: {str(exc)[:300]}",
            status_code=502,
            code="queue_error",
        ) from exc
    return doc


@router.get("/documents/{document_id}", response_model=DocumentRead)
def get_document(document_id: str, db: Session = Depends(get_db)):
    doc = db.get(Document, document_id)
    if doc is None:
        raise NotFoundError("文档不存在")
    return doc


@router.get("/documents/{document_id}/download")
async def download_document(
    document_id: str,
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
):
    doc = db.get(Document, document_id)
    if doc is None:
        raise NotFoundError("文档不存在")
    raw = await anyio.to_thread.run_sync(lambda: storage.get_bytes(doc.object_key))
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.original_filename)}"
    }
    return Response(content=raw, media_type=doc.mime_type, headers=headers)


@router.delete("/documents/{document_id}")
async def delete_document(
    document_id: str,
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
    vector_store: MilvusVectorStore = Depends(get_vector_store),
    graph_store: GraphStore = Depends(get_graph_store),
):
    doc = db.get(Document, document_id)
    if doc is None:
        raise NotFoundError("文档不存在")
    warnings: list[str] = []
    if doc.object_key:
        try:
            await anyio.to_thread.run_sync(lambda: storage.delete_object(doc.object_key))
        except AppServiceError as exc:
            warnings.append(exc.message)
    try:
        await anyio.to_thread.run_sync(lambda: vector_store.delete_document(document_id))
    except AppServiceError as exc:
        warnings.append(exc.message)
    try:
        await anyio.to_thread.run_sync(lambda: graph_store.delete_document_graph(document_id))
    except AppServiceError as exc:
        warnings.append(exc.message)
    db.delete(doc)
    db.commit()
    return {"ok": True, "document_id": document_id, "warnings": warnings}


@router.post("/documents/{document_id}/reindex", response_model=DocumentRead)
async def reindex_document(
    document_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
):
    doc = db.get(Document, document_id)
    if doc is None:
        raise NotFoundError("文档不存在")
    db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
    doc.status = "queued"
    doc.stage = "queued"
    doc.progress = 0
    doc.task_id = None
    doc.error = None
    doc.chunk_count = 0
    doc.entity_count = 0
    doc.relation_count = 0
    doc.updated_at = utcnow()
    db.commit()
    db.refresh(doc)
    try:
        task_id = await anyio.to_thread.run_sync(enqueue_ingest, doc.id)
        if settings.celery_task_always_eager:
            db.expire_all()
            db.refresh(doc)
        else:
            doc.task_id = task_id
            db.commit()
            db.refresh(doc)
    except Exception as exc:
        db.expire_all()
        existing = db.get(Document, document_id)
        if existing is not None:
            if existing.status != "failed":
                existing.status = "failed"
                existing.stage = "failed"
                existing.error = f"Celery 任务入队/执行失败：{type(exc).__name__}: {str(exc)[:800]}"
                existing.updated_at = utcnow()
                db.commit()
            doc = existing
        if isinstance(exc, AppServiceError):
            raise
        raise UpstreamServiceError(
            f"重新索引任务入队失败：{type(exc).__name__}: {str(exc)[:300]}",
            status_code=502,
            code="queue_error",
        ) from exc
    return doc


@router.get("/entities")
def search_entities(
    q: str = Query(default="", max_length=200),
    knowledge_base_id: str = Query(default="default", max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    graph_store: GraphStore = Depends(get_graph_store),
):
    if not q.strip():
        return []
    return graph_store.search_entities(q.strip(), limit=limit, knowledge_base_id=knowledge_base_id)
