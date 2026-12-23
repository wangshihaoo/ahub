"""Celery ingestion pipeline: MinIO -> parse/chunk -> Bailian embeddings -> Milvus + Neo4j."""

from __future__ import annotations

import logging

from sqlalchemy import delete

from app.config import get_settings
from app.database import init_db, session_scope
from app.models import Document, DocumentChunk, utcnow
from app.services.bailian import BailianSyncClient
from app.services.document_processing import chunk_pages, extract_pages
from app.services.extraction import extract_graph_from_chunks
from app.services.graph_store import GraphStore
from app.services.storage import ObjectStorage
from app.services.vector_store import MilvusVectorStore
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)


def _update_document(document_id: str, **fields) -> None:
    with session_scope() as db:
        doc = db.get(Document, document_id)
        if doc is not None:
            for key, value in fields.items():
                setattr(doc, key, value)
            doc.updated_at = utcnow()


@celery_app.task(bind=True, name="app.tasks.ingest.ingest_document")
def ingest_document(self, document_id: str) -> dict:
    settings = get_settings()
    init_db()
    task_id = getattr(self.request, "id", None)
    try:
        with session_scope() as db:
            document = db.get(Document, document_id)
            if document is None:
                raise ValueError(f"文档不存在：{document_id}")
            document.status = "processing"
            document.stage = "downloading"
            document.progress = 5
            document.error = None
            document.task_id = task_id or document.task_id
            document.updated_at = utcnow()
            object_key = document.object_key
            filename = document.filename
            mime_type = document.mime_type
            knowledge_base_id = document.knowledge_base_id

        storage = ObjectStorage(settings)
        raw = storage.get_bytes(object_key)
        _update_document(document_id, stage="parsing", progress=15)
        pages = extract_pages(raw, filename, mime_type)
        drafts = chunk_pages(pages, chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)
        if not drafts:
            raise ValueError("文档未生成任何可索引的切片")

        _update_document(
            document_id,
            stage="embedding",
            progress=25,
            chunk_count=len(drafts),
            meta={"pages": len(pages), "chunk_size": settings.chunk_size, "chunk_overlap": settings.chunk_overlap},
        )
        bailian = BailianSyncClient(settings)
        texts = [draft.text for draft in drafts]
        vectors = bailian.embed_texts(texts)
        if len(vectors) != len(drafts):
            raise ValueError("Embedding 返回数量与切片数量不一致")

        records = []
        chunk_rows = []
        for draft, vector in zip(drafts, vectors):
            chunk_id = f"{document_id}:{draft.chunk_index}"
            records.append(
                {
                    "chunk_id": chunk_id,
                    "document_id": document_id,
                    "knowledge_base_id": knowledge_base_id,
                    "filename": filename,
                    "chunk_index": draft.chunk_index,
                    "content": draft.text,
                    "embedding": vector,
                    "page_start": draft.page_start or 0,
                    "page_end": draft.page_end or 0,
                    "token_estimate": draft.token_estimate,
                    "content_hash": draft.content_hash,
                }
            )
            chunk_rows.append(
                DocumentChunk(
                    id=chunk_id,
                    document_id=document_id,
                    chunk_index=draft.chunk_index,
                    milvus_pk=chunk_id,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    char_start=draft.char_start,
                    char_end=draft.char_end,
                    token_estimate=draft.token_estimate,
                    content_hash=draft.content_hash,
                )
            )
        _update_document(document_id, stage="vectorizing", progress=50)
        vector_store = MilvusVectorStore(settings)
        vector_store.ensure_collection()
        vector_store.delete_document(document_id)
        vector_store.upsert_chunks(records)
        with session_scope() as db:
            db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            db.add_all(chunk_rows)
            doc = db.get(Document, document_id)
            if doc is not None:
                doc.stage = "graph"
                doc.progress = 65
                doc.chunk_count = len(chunk_rows)
                doc.updated_at = utcnow()

        graph_chunks = [
            {
                "chunk_id": record["chunk_id"],
                "chunk_index": record["chunk_index"],
                "content": record["content"],
                "filename": record["filename"],
                "page_start": record["page_start"],
                "page_end": record["page_end"],
                "preview": record["content"][:300],
            }
            for record in records
        ]
        entities, relations = extract_graph_from_chunks(
            bailian,
            knowledge_base_id=knowledge_base_id,
            chunks=graph_chunks,
            max_chunks=settings.graph_extraction_max_chunks,
        )
        graph_store = GraphStore(settings)
        try:
            graph_store.ensure_constraints()
        except Exception as exc:  # constraint creation is best-effort
            logger.warning("Neo4j constraints skipped: %s", exc)
        graph_store.replace_document_graph(
            document_id=document_id,
            knowledge_base_id=knowledge_base_id,
            filename=filename,
            chunks=graph_chunks,
            entities=entities,
            relations=relations,
        )
        graph_store.close()
        _update_document(
            document_id,
            status="completed",
            stage="completed",
            progress=100,
            chunk_count=len(chunk_rows),
            entity_count=len(entities),
            relation_count=len(relations),
            error=None,
        )
        return {
            "document_id": document_id,
            "status": "completed",
            "chunk_count": len(chunk_rows),
            "entity_count": len(entities),
            "relation_count": len(relations),
        }
    except Exception as exc:
        logger.exception("Document ingestion failed for %s", document_id)
        message = f"{type(exc).__name__}: {str(exc)}"[:2000]
        try:
            _update_document(
                document_id,
                status="failed",
                stage="failed",
                error=message,
            )
        except Exception:
            logger.exception("Could not mark document %s as failed", document_id)
        raise


def enqueue_ingest(document_id: str) -> str:
    settings = get_settings()
    result = ingest_document.apply_async(args=[document_id], queue=settings.celery_queue)
    return str(result.id)


@celery_app.task(name="app.tasks.ingest.ping")
def ping(value: str = "ok") -> dict:
    """Infrastructure smoke task: verifies broker consumption and result backend."""

    return {"pong": value, "queue": get_settings().celery_queue}
