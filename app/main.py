"""FastAPI application entry point."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import attachments, chat, conversations, filesystem, health, knowledge, models, tasks, tools, workspace
from app.config import BASE_DIR, get_settings
from app.database import init_db, session_scope
from app.deps import (
    get_graph_store,
    get_object_storage,
    get_vector_store,
)
from app.models import KnowledgeBase
from app.services.errors import AppServiceError

logger = logging.getLogger("ahub")
FRONTEND_DIR = BASE_DIR / "frontend"


def _seed_default_knowledge_base() -> None:
    settings = get_settings()
    with session_scope() as db:
        if db.get(KnowledgeBase, "default") is None:
            db.add(
                KnowledgeBase(
                    id="default",
                    name="本地知识库",
                    description="默认启用的本地知识库（PostgreSQL + Milvus + Neo4j + MinIO + Redis/Celery）",
                    embedding_model=settings.bailian_embedding_model,
                    embedding_dim=settings.bailian_embedding_dimensions,
                    is_default=True,
                )
            )


def _bootstrap_external_services() -> None:
    for name, operation in (
        ("MinIO", lambda: get_object_storage().ensure_bucket()),
        ("Milvus", lambda: get_vector_store().ensure_collection()),
        ("Neo4j", lambda: get_graph_store().ensure_constraints()),
    ):
        try:
            operation()
            logger.info("%s initialization completed", name)
        except Exception as exc:  # keep API available for diagnostics even if one service is down
            logger.warning("%s initialization skipped: %s", name, exc)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    try:
        init_db()
        _seed_default_knowledge_base()
    except Exception:
        logger.exception("Database initialization failed; API will start in degraded mode")
    if settings.init_external_services_on_startup:
        await anyio.to_thread.run_sync(_bootstrap_external_services)
    yield
    try:
        get_graph_store_cached_instance = get_graph_store()
        get_graph_store_cached_instance.close()
    except Exception:
        pass


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    application = FastAPI(
        title="AHub API",
        version=__version__,
        description="ChatGPT-style local AI agent workspace with a default local knowledge base.",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(AppServiceError)
    async def app_service_error_handler(_: Request, exc: AppServiceError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
        )

    @application.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": f"服务器内部错误：{type(exc).__name__}", "code": "internal_error"},
        )

    for router in (
        health.router,
        models.router,
        tools.router,
        workspace.router,
        conversations.router,
        chat.router,
        attachments.router,
        filesystem.router,
        knowledge.router,
        tasks.router,
    ):
        application.include_router(router)

    if FRONTEND_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @application.get("/", include_in_schema=False)
        def serve_index():
            return FileResponse(str(FRONTEND_DIR / "index.html"))

        @application.get("/index.html", include_in_schema=False)
        def serve_index_alias():
            return FileResponse(str(FRONTEND_DIR / "index.html"))
    else:  # pragma: no cover - only before frontend files are generated
        @application.get("/", include_in_schema=False)
        def missing_frontend():
            return JSONResponse({"detail": "frontend directory is not built yet"})

    return application


app = create_app()
