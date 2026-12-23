from __future__ import annotations

import asyncio
import math
import os
import uuid

import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.database import session_scope
from app.main import app
from app.models import Document, DocumentChunk
from app.services.bailian import BailianSyncClient
from app.services.errors import UpstreamServiceError
from app.services.graph_store import GraphStore
from app.services.rag import RagService
from app.services.storage import ObjectStorage
from app.services.vector_store import MilvusVectorStore
from app.tasks.celery_app import celery_app

pytestmark = pytest.mark.infra

if os.getenv("RUN_INFRA_TESTS") != "1":
    pytest.skip("set RUN_INFRA_TESTS=1 to exercise PostgreSQL/Redis/Milvus/Neo4j/MinIO", allow_module_level=True)

VECTOR = [1.0 / math.sqrt(get_settings().milvus_vector_dim)] * get_settings().milvus_vector_dim


@pytest.fixture(autouse=True)
def fake_bailian(monkeypatch):
    monkeypatch.setattr(BailianSyncClient, "embed_texts", lambda self, texts: [list(VECTOR) for _ in texts])

    def extract(self, messages, *, temperature=0.1):
        return {
            "entities": [
                {"name": "AHubIntegrationEntity", "type": "产品", "description": "集成测试实体"},
                {"name": "Milvus", "type": "技术", "description": "向量数据库"},
            ],
            "relations": [
                {
                    "source": "AHubIntegrationEntity",
                    "target": "Milvus",
                    "type": "STORES_CHUNKS_IN",
                    "description": "把切片向量写入 Milvus",
                }
            ],
        }

    monkeypatch.setattr(BailianSyncClient, "chat_json", extract)


class FakeAsyncBailian:
    async def embed_texts(self, texts):
        return [list(VECTOR) for _ in texts]

    async def rerank(self, query, documents, *, top_n=None):
        limit = min(len(documents), top_n or len(documents))
        return [{"index": index, "relevance_score": 1.0 - index * 0.01} for index in range(limit)]


def test_real_infrastructure_end_to_end_document_lifecycle():
    settings = get_settings()
    assert settings.enable_local_kb_default is True
    assert settings.celery_task_always_eager is True  # supplied for this test run

    marker = uuid.uuid4().hex[:8]
    text = (
        f"AHub 集成测试文档 {marker}。AHubIntegrationEntity 使用 Milvus 存储全部文档切片向量，"
        "并使用 Neo4j 存储抽取出的实体、关系与原文切片对应关系。原始文件由 MinIO 保存，"
        "结构化元数据由 PostgreSQL 保存，异步解析任务由 Redis 与 Celery 调度。"
    ).encode("utf-8")

    client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    assert client.ping() is True
    client.close()
    broker = redis.Redis.from_url(settings.celery_broker_url, socket_connect_timeout=2, socket_timeout=2)
    assert broker.ping() is True
    broker.close()
    result_backend = redis.Redis.from_url(settings.celery_result_backend, socket_connect_timeout=2, socket_timeout=2)
    result_backend.set("ahub:test:result-backend", marker, ex=60)
    assert result_backend.get("ahub:test:result-backend") == marker.encode()
    result_backend.delete("ahub:test:result-backend")
    result_backend.close()
    conn = celery_app.connection()
    conn.ensure_connection(max_retries=1, timeout=3)
    conn.release()

    storage = ObjectStorage(settings)
    vectors = MilvusVectorStore(settings)
    graph = GraphStore(settings)
    for ok, detail in (storage.health(), vectors.health(), graph.health()):
        assert ok, detail

    document_id = None
    object_key = None
    try:
        with TestClient(app) as api:
            response = api.post(
                "/api/knowledge/documents",
                files={"file": ("integration.txt", text, "text/plain")},
                data={"knowledge_base_id": "default"},
            )
            assert response.status_code == 200, response.text
            data = response.json()
            document_id = data["id"]
            object_key = f"default/{document_id}/integration.txt"
            assert data["status"] == "completed", data
            assert data["chunk_count"] >= 1
            assert data["entity_count"] >= 2
            assert data["relation_count"] >= 1

        with session_scope() as db:
            document = db.get(Document, document_id)
            assert document is not None and document.status == "completed"
            chunks = list(db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document_id)).all())
            assert len(chunks) == document.chunk_count
            assert all(chunk.milvus_pk == chunk.id for chunk in chunks)

        assert storage.get_bytes(object_key) == text

        vector_hits = vectors.search(VECTOR, knowledge_base_id="default", limit=50)
        assert any(hit["document_id"] == document_id and "AHub 集成测试文档" in hit["content"] for hit in vector_hits)

        rag = RagService(settings, FakeAsyncBailian(), vectors)
        hits, reranked = asyncio.run(
            rag.retrieve("AHubIntegrationEntity 使用什么存储切片？", top_k=5, knowledge_base_id="default", use_rerank=True)
        )
        assert reranked is True
        assert any(hit["document_id"] == document_id for hit in hits)

        entity_hits = graph.search_entities("AHubIntegrationEntity", knowledge_base_id="default", limit=20)
        assert any(item["name"] == "AHubIntegrationEntity" for item in entity_hits)
        stats = graph.stats("default")
        assert stats["entities"] >= 2 and stats["relations"] >= 1 and stats["chunks"] >= 1

        with TestClient(app) as api:
            listing = api.get("/api/knowledge/documents", params={"knowledge_base_id": "default"})
            assert listing.status_code == 200
            assert any(row["id"] == document_id for row in listing.json())
            deleted = api.delete(f"/api/knowledge/documents/{document_id}")
            assert deleted.status_code == 200, deleted.text
            assert deleted.json()["warnings"] == []

        with session_scope() as db:
            assert db.get(Document, document_id) is None
            assert db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document_id)).all() == []

        with pytest.raises(UpstreamServiceError):
            storage.get_bytes(object_key)
        vector_hits_after = vectors.search(VECTOR, knowledge_base_id="default", limit=50)
        assert not any(hit["document_id"] == document_id for hit in vector_hits_after)
        entity_hits_after = graph.search_entities("AHubIntegrationEntity", knowledge_base_id="default", limit=20)
        assert not any(item["name"] == "AHubIntegrationEntity" for item in entity_hits_after)
        document_id = None
    finally:
        graph.close()
        if document_id:
            # Best-effort cleanup if an assertion failed mid-test.
            try:
                if object_key:
                    storage.delete_object(object_key)
                vectors.delete_document(document_id)
                graph.delete_document_graph(document_id)
            except Exception:
                pass
            with session_scope() as db:
                document = db.get(Document, document_id)
                if document is not None:
                    db.delete(document)
