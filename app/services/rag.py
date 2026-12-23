"""Local knowledge-base retrieval, Bailian reranking and prompt context building."""

from __future__ import annotations

import logging
from typing import Any

import anyio

from app.config import Settings
from app.services.bailian import BailianService
from app.services.errors import AppServiceError
from app.services.vector_store import MilvusVectorStore

logger = logging.getLogger(__name__)


class RagService:
    def __init__(self, settings: Settings, bailian: BailianService, vector_store: MilvusVectorStore):
        self.settings = settings
        self.bailian = bailian
        self.vector_store = vector_store

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int | None = None,
        knowledge_base_id: str = "default",
        use_rerank: bool = True,
        score_threshold: float | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        top_k = top_k or self.settings.rag_top_k
        threshold = self.settings.rag_score_threshold if score_threshold is None else score_threshold
        if len(query) > 8000:
            query = query[:8000]
        embeddings = await self.bailian.embed_texts([query])
        query_vector = embeddings[0]
        if len(query_vector) != self.settings.milvus_vector_dim:
            raise AppServiceError(
                f"Embedding 维度 {len(query_vector)} 与 MILVUS_VECTOR_DIM={self.settings.milvus_vector_dim} 不一致。",
                status_code=500,
                code="embedding_dimension_mismatch",
            )
        candidate_limit = max(top_k, top_k * max(1, self.settings.rag_candidate_multiplier)) if use_rerank else top_k
        candidates = await anyio.to_thread.run_sync(
            lambda: self.vector_store.search(
                query_vector, knowledge_base_id=knowledge_base_id, limit=candidate_limit
            )
        )
        candidates = [hit for hit in candidates if hit.get("content")]
        if not candidates:
            return [], False
        if use_rerank:
            final_k = min(top_k, max(1, self.settings.rag_rerank_top_n))
            try:
                reranked = await self.bailian.rerank(
                    query, [hit["content"] for hit in candidates], top_n=final_k
                )
                hits = []
                for row in reranked:
                    hit = dict(candidates[row["index"]])
                    hit["score"] = float(row["relevance_score"])
                    hit["score_type"] = "rerank"
                    if hit["score"] >= threshold:
                        hits.append(hit)
                return hits[:final_k], True
            except AppServiceError as exc:
                logger.warning("Bailian rerank failed, using vector scores: %s", exc)
        hits = []
        for hit in candidates[:top_k]:
            if float(hit.get("score", 0.0)) >= threshold:
                hits.append(hit)
        return hits, False

    def build_context(self, hits: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        if not hits:
            return "", []
        blocks: list[str] = []
        citations: list[dict[str, Any]] = []
        for idx, hit in enumerate(hits, start=1):
            filename = hit.get("filename") or "未知文档"
            page_start = hit.get("page_start")
            page_end = hit.get("page_end")
            page_label = ""
            if page_start:
                page_label = f"，第 {page_start} 页" if page_start == page_end or not page_end else f"，第 {page_start}-{page_end} 页"
            score = hit.get("score", 0.0)
            blocks.append(
                f"[{idx}] 来源：{filename}{page_label}（相关度 {float(score):.4f}，{hit.get('score_type', 'vector')}）\n{hit.get('content', '')}"
            )
            citations.append(
                {
                    "index": idx,
                    "chunk_id": hit.get("chunk_id", ""),
                    "document_id": hit.get("document_id", ""),
                    "filename": filename,
                    "score": float(score),
                    "score_type": hit.get("score_type", "vector"),
                    "chunk_index": hit.get("chunk_index"),
                    "page_start": page_start,
                    "page_end": page_end,
                    "snippet": str(hit.get("content", ""))[:500],
                }
            )
        context = (
            "以下是从本地知识库检索到的参考资料。请优先依据这些资料回答；"
            "引用资料中的事实时，在句末使用对应的编号，例如 [1]、[2]。"
            "如果资料不足以回答，请明确说明并给出通用回答，不要编造引用。\n\n"
            + "\n\n".join(blocks)
        )
        return context, citations
