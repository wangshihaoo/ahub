"""Health and safe runtime configuration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app import __version__
from app.config import Settings
from app.database import database_health
from app.deps import (
    get_graph_store,
    get_object_storage,
    get_settings_dep,
    get_vector_store,
)
from app.schemas import HealthComponent, HealthResponse
from app.services.graph_store import GraphStore
from app.services.storage import ObjectStorage
from app.services.vector_store import MilvusVectorStore

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health", response_model=HealthResponse)
def health(
    settings: Settings = Depends(get_settings_dep),
    vector_store: MilvusVectorStore = Depends(get_vector_store),
    graph_store: GraphStore = Depends(get_graph_store),
    storage: ObjectStorage = Depends(get_object_storage),
):
    components: dict[str, HealthComponent] = {}
    db_ok, db_detail = database_health()
    components["postgresql"] = HealthComponent(ok=db_ok, detail=db_detail)

    try:
        import redis as redis_lib

        client = redis_lib.Redis.from_url(
            settings.redis_url, socket_connect_timeout=2, socket_timeout=2
        )
        try:
            pong = client.ping()
            components["redis"] = HealthComponent(ok=bool(pong), detail="ok" if pong else "no PONG")
        finally:
            client.close()
    except Exception as exc:
        components["redis"] = HealthComponent(ok=False, detail=f"{type(exc).__name__}: {str(exc)[:300]}")

    for name, checker in (
        ("milvus", vector_store.health),
        ("neo4j", graph_store.health),
        ("minio", storage.health),
    ):
        try:
            ok, detail = checker()
        except Exception as exc:
            ok, detail = False, f"{type(exc).__name__}: {str(exc)[:300]}"
        components[name] = HealthComponent(ok=ok, detail=detail[:500])

    overall_ok = all(component.ok for component in components.values())
    return HealthResponse(
        status="ok" if overall_ok else "degraded",
        app=settings.app_name,
        version=__version__,
        components=components,
        configuration={
            "openai_configured": settings.openai_configured,
            "bailian_configured": settings.bailian_configured,
            "celery_queue": settings.celery_queue,
            "default_use_knowledge_base": settings.enable_local_kb_default,
        },
    )


@router.get("/config")
def runtime_config(settings: Settings = Depends(get_settings_dep)):
    from app.services.document_processing import SUPPORTED_EXTENSIONS

    return {
        "app_name": settings.app_name,
        "version": __version__,
        "openai_configured": settings.openai_configured,
        "bailian_configured": settings.bailian_configured,
        "default_model": settings.openai_default_model or None,
        "default_use_knowledge_base": settings.enable_local_kb_default,
        "rag_top_k": settings.rag_top_k,
        "rag_rerank_top_n": settings.rag_rerank_top_n,
        "max_upload_bytes": settings.max_upload_bytes,
        "max_chat_image_bytes": settings.max_chat_image_bytes,
        "max_chat_images_per_message": settings.max_chat_images_per_message,
        "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        "knowledge_base_id": "default",
        "embedding_model": settings.bailian_embedding_model,
        "rerank_model": settings.bailian_rerank_model,
        "kb_llm_model": settings.bailian_llm_model,
    }
