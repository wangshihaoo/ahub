"""Application configuration loaded from the project .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_name: str = "AHub"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: str = "http://127.0.0.1:8000,http://localhost:8000"

    # PostgreSQL: the user's .env uses the lowercase key "postgresql".
    postgresql: str = Field(
        default="postgresql+psycopg://postgres:postgres@localhost:5432/agent_rag",
        validation_alias=AliasChoices("postgresql", "POSTGRESQL", "DATABASE_URL"),
    )
    db_pool_size: int = 10
    db_max_overflow: int = 20

    redis_url: str = "redis://127.0.0.1:6379/2"
    celery_broker_url: str = "redis://127.0.0.1:6379/0"
    celery_result_backend: str = "redis://127.0.0.1:6379/1"
    celery_queue: str = "agent_rag"
    celery_task_always_eager: bool = False

    milvus_uri: str = "http://127.0.0.1:19530"
    milvus_db_name: str = "rag_enterprise"
    milvus_collection_name: str = "documents"
    milvus_vector_dim: int = 1024
    milvus_token: str = ""
    milvus_timeout: float = 10.0

    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"

    minio_endpoint: str = "127.0.0.1:9000"
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_bucket_name: str = "knowledge-base"
    minio_secure: bool = False

    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_default_model: str = ""
    openai_timeout_seconds: float = 120.0
    openai_max_retries: int = 2

    dashscope_api_key: str = ""
    bailian_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    bailian_llm_model: str = "qwen-plus"
    bailian_embedding_model: str = "text-embedding-v4"
    bailian_embedding_dimensions: int = 1024
    bailian_rerank_model: str = "gte-rerank-v2"
    bailian_rerank_url: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    bailian_timeout_seconds: float = 90.0
    bailian_embedding_batch_size: int = 10

    rag_top_k: int = 8
    rag_rerank_top_n: int = 5
    rag_candidate_multiplier: int = 3
    rag_score_threshold: float = 0.0
    chunk_size: int = 1000
    chunk_overlap: int = 150
    enable_local_kb_default: bool = True
    graph_extraction_max_chunks: int = 20

    max_upload_bytes: int = 25 * 1024 * 1024
    chat_attachments_dir: str = str(BASE_DIR / "data" / "chat-attachments")
    max_chat_image_bytes: int = 10 * 1024 * 1024
    max_chat_images_per_message: int = 8
    max_tool_rounds: int = 6
    agent_max_history_messages: int = 40
    tool_result_max_chars: int = 12000
    fetch_url_timeout_seconds: float = 15.0
    fetch_url_max_bytes: int = 1_000_000
    init_external_services_on_startup: bool = True

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def openai_configured(self) -> bool:
        return bool(self.openai_api_key.strip())

    @property
    def bailian_configured(self) -> bool:
        return bool(self.dashscope_api_key.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
