"""FastAPI dependency providers (easy to override in tests)."""

from __future__ import annotations

from functools import lru_cache

from fastapi import Depends

from app.config import Settings, get_settings
from app.services.bailian import BailianService
from app.services.chat_service import ChatService
from app.services.graph_store import GraphStore
from app.services.openai_service import OpenAIService
from app.services.rag import RagService
from app.services.storage import ObjectStorage
from app.services.vector_store import MilvusVectorStore


def get_settings_dep() -> Settings:
    return get_settings()


@lru_cache(maxsize=1)
def get_openai_service_cached() -> OpenAIService:
    return OpenAIService(get_settings())


def get_openai_service() -> OpenAIService:
    return get_openai_service_cached()


@lru_cache(maxsize=1)
def get_bailian_service_cached() -> BailianService:
    return BailianService(get_settings())


def get_bailian_service() -> BailianService:
    return get_bailian_service_cached()


@lru_cache(maxsize=1)
def get_vector_store_cached() -> MilvusVectorStore:
    return MilvusVectorStore(get_settings())


def get_vector_store() -> MilvusVectorStore:
    return get_vector_store_cached()


@lru_cache(maxsize=1)
def get_graph_store_cached() -> GraphStore:
    return GraphStore(get_settings())


def get_graph_store() -> GraphStore:
    return get_graph_store_cached()


@lru_cache(maxsize=1)
def get_object_storage_cached() -> ObjectStorage:
    return ObjectStorage(get_settings())


def get_object_storage() -> ObjectStorage:
    return get_object_storage_cached()


def get_rag_service(
    settings: Settings = Depends(get_settings_dep),
    bailian: BailianService = Depends(get_bailian_service),
    vector_store: MilvusVectorStore = Depends(get_vector_store),
) -> RagService:
    return RagService(settings, bailian, vector_store)


def get_chat_service(
    settings: Settings = Depends(get_settings_dep),
    ai: OpenAIService = Depends(get_openai_service),
    rag: RagService = Depends(get_rag_service),
) -> ChatService:
    return ChatService(settings, ai, rag)


def clear_dependency_caches() -> None:
    for fn in (
        get_openai_service_cached,
        get_bailian_service_cached,
        get_vector_store_cached,
        get_graph_store_cached,
        get_object_storage_cached,
    ):
        fn.cache_clear()
