"""Milvus vector store holding every document chunk and its embedding."""

from __future__ import annotations

import logging
from typing import Any

from pymilvus import DataType, MilvusClient

from app.config import Settings
from app.services.errors import ServiceNotConfigured, UpstreamServiceError

logger = logging.getLogger(__name__)


def _escape_filter(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class MilvusVectorStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: MilvusClient | None = None

    def _new_client(self, *, db_name: str | None = None) -> MilvusClient:
        token = self.settings.milvus_token.strip() or None
        kwargs: dict[str, Any] = {
            "uri": self.settings.milvus_uri.strip(),
            "token": token,
            "timeout": self.settings.milvus_timeout,
        }
        if db_name:
            kwargs["db_name"] = db_name
        try:
            return MilvusClient(**kwargs)
        except Exception as exc:
            raise UpstreamServiceError(
                f"连接 Milvus 失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="milvus_error",
            ) from exc

    def ensure_collection(self) -> None:
        db_name = self.settings.milvus_db_name.strip()
        base = self._new_client()
        try:
            databases = base.list_databases()
            if isinstance(databases, list) and db_name not in databases:
                base.create_database(db_name)
        except Exception as exc:
            logger.warning("Could not ensure Milvus database %s: %s", db_name, exc)
        client = self._new_client(db_name=db_name)
        collection = self.settings.milvus_collection_name
        try:
            if client.has_collection(collection):
                info = client.describe_collection(collection)
                fields = {str(field.get("name")): field for field in info.get("fields", [])}
                required = {
                    "chunk_id", "document_id", "knowledge_base_id", "filename", "chunk_index",
                    "content", "embedding", "page_start", "page_end", "token_estimate", "content_hash",
                }
                missing = sorted(required - set(fields))
                if missing:
                    raise UpstreamServiceError(
                        f"Milvus 集合 {collection} 缺少字段：{', '.join(missing)}。请迁移或使用新的 MILVUS_COLLECTION_NAME。",
                        status_code=502,
                        code="milvus_schema_mismatch",
                    )
                embedding_params = fields["embedding"].get("params") or {}
                existing_dim = int(embedding_params.get("dim") or 0)
                if existing_dim != self.settings.milvus_vector_dim:
                    raise UpstreamServiceError(
                        f"Milvus 集合 {collection} 的向量维度为 {existing_dim}，与 MILVUS_VECTOR_DIM={self.settings.milvus_vector_dim} 不一致。",
                        status_code=502,
                        code="milvus_dimension_mismatch",
                    )
                self._client = client
                return
            schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
            schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=128)
            schema.add_field("document_id", DataType.VARCHAR, max_length=64)
            schema.add_field("knowledge_base_id", DataType.VARCHAR, max_length=64)
            schema.add_field("filename", DataType.VARCHAR, max_length=512)
            schema.add_field("chunk_index", DataType.INT64)
            schema.add_field("content", DataType.VARCHAR, max_length=65535)
            schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=self.settings.milvus_vector_dim)
            schema.add_field("page_start", DataType.INT64)
            schema.add_field("page_end", DataType.INT64)
            schema.add_field("token_estimate", DataType.INT64)
            schema.add_field("content_hash", DataType.VARCHAR, max_length=64)
            index_params = client.prepare_index_params()
            index_params.add_index(
                field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE"
            )
            client.create_collection(
                collection_name=collection,
                schema=schema,
                index_params=index_params,
                consistency_level="Strong",
            )
            self._client = client
        except UpstreamServiceError:
            raise
        except Exception as exc:
            raise UpstreamServiceError(
                f"初始化 Milvus 集合失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="milvus_error",
            ) from exc

    def _get_client(self) -> MilvusClient:
        if self._client is None:
            self.ensure_collection()
        assert self._client is not None
        return self._client

    def upsert_chunks(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        client = self._get_client()
        try:
            client.upsert(collection_name=self.settings.milvus_collection_name, data=records)
        except Exception as exc:
            raise UpstreamServiceError(
                f"写入 Milvus 失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="milvus_error",
            ) from exc

    def delete_document(self, document_id: str) -> None:
        client = self._get_client()
        escaped = _escape_filter(document_id)
        try:
            client.delete(
                collection_name=self.settings.milvus_collection_name,
                filter=f'document_id == "{escaped}"',
            )
        except Exception as exc:
            raise UpstreamServiceError(
                f"删除 Milvus 切片失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="milvus_error",
            ) from exc

    def search(
        self,
        query_vector: list[float],
        *,
        knowledge_base_id: str = "default",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        client = self._get_client()
        kb = _escape_filter(knowledge_base_id)
        output_fields = [
            "chunk_id", "document_id", "knowledge_base_id", "filename", "chunk_index",
            "content", "page_start", "page_end", "token_estimate", "content_hash",
        ]
        try:
            results = client.search(
                collection_name=self.settings.milvus_collection_name,
                data=[query_vector],
                anns_field="embedding",
                limit=limit,
                filter=f'knowledge_base_id == "{kb}"',
                output_fields=output_fields,
                search_params={"metric_type": "COSINE", "params": {}},
            )
        except Exception as exc:
            raise UpstreamServiceError(
                f"Milvus 检索失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="milvus_error",
            ) from exc
        hits: list[dict[str, Any]] = []
        for row in (results[0] if results else []):
            entity = row.get("entity", row) if isinstance(row, dict) else {}
            distance = row.get("distance", row.get("score", 0.0)) if isinstance(row, dict) else 0.0
            hits.append(
                {
                    "chunk_id": str(entity.get("chunk_id") or row.get("id") or ""),
                    "document_id": str(entity.get("document_id") or ""),
                    "filename": str(entity.get("filename") or ""),
                    "content": str(entity.get("content") or ""),
                    "chunk_index": entity.get("chunk_index"),
                    "page_start": entity.get("page_start"),
                    "page_end": entity.get("page_end"),
                    "knowledge_base_id": str(entity.get("knowledge_base_id") or knowledge_base_id),
                    "score": float(distance or 0.0),
                    "score_type": "vector",
                }
            )
        return hits

    def health(self) -> tuple[bool, str]:
        try:
            base = self._new_client()
            base.list_collections()
            return True, "ok"
        except Exception as exc:  # pragma: no cover - live service
            return False, f"{type(exc).__name__}: {exc}"
