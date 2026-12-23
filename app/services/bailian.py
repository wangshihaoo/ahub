"""Aliyun Bailian (DashScope) integrations for KB LLM, Embedding and Rerank."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx
from openai import AsyncOpenAI, OpenAI

from app.config import Settings
from app.services.errors import ServiceNotConfigured, UpstreamServiceError

logger = logging.getLogger(__name__)


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from model output, tolerating code fences and prose."""

    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        candidate = cleaned[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise UpstreamServiceError("百炼模型返回的 JSON 无法解析。", status_code=502) from exc
    raise UpstreamServiceError("百炼模型未返回 JSON 对象。", status_code=502)


class BailianService:
    """Knowledge-base-only model calls (separate key from the main chat key)."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: AsyncOpenAI | None = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.dashscope_api_key.strip())

    def _require_key(self) -> str:
        if not self.configured:
            raise ServiceNotConfigured(
                "DASHSCOPE_API_KEY 尚未配置。请在 .env 中填写阿里云百炼 API Key 后重试。"
            )
        return self.settings.dashscope_api_key.strip()

    def _client_or_raise(self) -> AsyncOpenAI:
        key = self._require_key()
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=key,
                base_url=self.settings.bailian_base_url.strip(),
                timeout=self.settings.bailian_timeout_seconds,
                max_retries=1,
            )
        return self._client

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        client = self._client_or_raise()
        vectors: list[list[float]] = []
        batch_size = max(1, self.settings.bailian_embedding_batch_size)
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            kwargs: dict[str, Any] = {
                "model": self.settings.bailian_embedding_model,
                "input": batch,
            }
            if self.settings.bailian_embedding_dimensions:
                kwargs["dimensions"] = self.settings.bailian_embedding_dimensions
            try:
                response = await client.embeddings.create(**kwargs)
            except Exception as exc:  # external service boundary
                raise UpstreamServiceError(
                    f"百炼 Embedding 调用失败：{type(exc).__name__}: {str(exc)[:500]}",
                    status_code=502,
                    code="bailian_embedding_error",
                ) from exc
            ordered = sorted(response.data, key=lambda item: getattr(item, "index", 0))
            vectors.extend([list(item.embedding) for item in ordered])
        if len(vectors) != len(texts):
            raise UpstreamServiceError("百炼 Embedding 返回数量与输入不一致。", status_code=502)
        return vectors

    async def rerank(
        self, query: str, documents: list[str], *, top_n: int | None = None
    ) -> list[dict[str, Any]]:
        if not documents:
            return []
        key = self._require_key()
        payload: dict[str, Any] = {
            "model": self.settings.bailian_rerank_model,
            "input": {"query": query, "documents": documents},
            "parameters": {"return_documents": False},
        }
        if top_n is not None:
            payload["parameters"]["top_n"] = max(1, min(top_n, len(documents)))
        try:
            async with httpx.AsyncClient(timeout=self.settings.bailian_timeout_seconds) as client:
                response = await client.post(
                    self.settings.bailian_rerank_url,
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            text = exc.response.text[:500]
            raise UpstreamServiceError(
                f"百炼 Rerank 返回 HTTP {exc.response.status_code}：{text}",
                status_code=502,
                code="bailian_rerank_error",
            ) from exc
        except Exception as exc:
            raise UpstreamServiceError(
                f"百炼 Rerank 调用失败：{type(exc).__name__}: {str(exc)[:500]}",
                status_code=502,
                code="bailian_rerank_error",
            ) from exc
        results = (data.get("output") or {}).get("results") or []
        normalized: list[dict[str, Any]] = []
        for row in results:
            if not isinstance(row, dict):
                continue
            index = row.get("index")
            score = row.get("relevance_score", row.get("score"))
            if isinstance(index, int) and 0 <= index < len(documents) and score is not None:
                normalized.append(
                    {
                        "index": index,
                        "relevance_score": float(score),
                        "document": documents[index],
                    }
                )
        normalized.sort(key=lambda item: item["relevance_score"], reverse=True)
        return normalized

    async def chat_json(
        self, messages: list[dict[str, str]], *, temperature: float = 0.1
    ) -> dict[str, Any]:
        client = self._client_or_raise()
        kwargs: dict[str, Any] = {
            "model": self.settings.bailian_llm_model,
            "messages": messages,
            "temperature": temperature,
        }
        try:
            response = await client.chat.completions.create(
                **kwargs, response_format={"type": "json_object"}
            )
        except Exception:
            # Some OpenAI-compatible Bailian models do not expose response_format.
            try:
                response = await client.chat.completions.create(**kwargs)
            except Exception as exc:
                raise UpstreamServiceError(
                    f"百炼 LLM 调用失败：{type(exc).__name__}: {str(exc)[:500]}",
                    status_code=502,
                    code="bailian_llm_error",
                ) from exc
        content = response.choices[0].message.content or ""
        return extract_json_object(content)

    async def chat_text(
        self, messages: list[dict[str, str]], *, temperature: float = 0.1
    ) -> str:
        client = self._client_or_raise()
        try:
            response = await client.chat.completions.create(
                model=self.settings.bailian_llm_model,
                messages=messages,
                temperature=temperature,
            )
        except Exception as exc:
            raise UpstreamServiceError(
                f"百炼 LLM 调用失败：{type(exc).__name__}: {str(exc)[:500]}",
                status_code=502,
                code="bailian_llm_error",
            ) from exc
        return response.choices[0].message.content or ""


class BailianSyncClient:
    """Synchronous variant used inside Celery workers."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: OpenAI | None = None

    def _require_key(self) -> str:
        key = self.settings.dashscope_api_key.strip()
        if not key:
            raise ServiceNotConfigured(
                "DASHSCOPE_API_KEY 尚未配置。请在 .env 中填写阿里云百炼 API Key 后重试。"
            )
        return key

    def _client_or_raise(self) -> OpenAI:
        key = self._require_key()
        if self._client is None:
            self._client = OpenAI(
                api_key=key,
                base_url=self.settings.bailian_base_url.strip(),
                timeout=self.settings.bailian_timeout_seconds,
                max_retries=1,
            )
        return self._client

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        client = self._client_or_raise()
        vectors: list[list[float]] = []
        for start in range(0, len(texts), max(1, self.settings.bailian_embedding_batch_size)):
            batch = texts[start : start + max(1, self.settings.bailian_embedding_batch_size)]
            kwargs: dict[str, Any] = {
                "model": self.settings.bailian_embedding_model,
                "input": batch,
            }
            if self.settings.bailian_embedding_dimensions:
                kwargs["dimensions"] = self.settings.bailian_embedding_dimensions
            try:
                response = client.embeddings.create(**kwargs)
            except Exception as exc:
                raise UpstreamServiceError(
                    f"百炼 Embedding 调用失败：{type(exc).__name__}: {str(exc)[:500]}",
                    status_code=502,
                    code="bailian_embedding_error",
                ) from exc
            ordered = sorted(response.data, key=lambda item: getattr(item, "index", 0))
            vectors.extend([list(item.embedding) for item in ordered])
        return vectors

    def chat_json(self, messages: list[dict[str, str]], *, temperature: float = 0.1) -> dict[str, Any]:
        client = self._client_or_raise()
        kwargs: dict[str, Any] = {
            "model": self.settings.bailian_llm_model,
            "messages": messages,
            "temperature": temperature,
        }
        try:
            response = client.chat.completions.create(
                **kwargs, response_format={"type": "json_object"}
            )
        except Exception:
            try:
                response = client.chat.completions.create(**kwargs)
            except Exception as exc:
                raise UpstreamServiceError(
                    f"百炼 LLM 调用失败：{type(exc).__name__}: {str(exc)[:500]}",
                    status_code=502,
                    code="bailian_llm_error",
                ) from exc
        return extract_json_object(response.choices[0].message.content or "")
