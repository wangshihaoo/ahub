"""MinIO object storage for original uploaded files."""

from __future__ import annotations

import io
from typing import Any

from minio import Minio
from minio.error import S3Error

from app.config import Settings
from app.services.errors import ServiceNotConfigured, UpstreamServiceError


class ObjectStorage:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: Minio | None = None

    @property
    def configured(self) -> bool:
        return bool(
            self.settings.minio_endpoint.strip()
            and self.settings.minio_access_key.strip()
            and self.settings.minio_secret_key.strip()
        )

    def _client_or_raise(self) -> Minio:
        if not self.configured:
            raise ServiceNotConfigured("MinIO 配置不完整，请检查 .env 中的 MINIO_* 变量。")
        if self._client is None:
            self._client = Minio(
                self.settings.minio_endpoint.strip(),
                access_key=self.settings.minio_access_key.strip(),
                secret_key=self.settings.minio_secret_key.strip(),
                secure=self.settings.minio_secure,
            )
        return self._client

    def ensure_bucket(self) -> None:
        client = self._client_or_raise()
        bucket = self.settings.minio_bucket_name
        try:
            if not client.bucket_exists(bucket):
                client.make_bucket(bucket)
        except Exception as exc:
            raise UpstreamServiceError(
                f"MinIO 初始化存储桶失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="minio_error",
            ) from exc

    def put_bytes(self, object_key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        self.ensure_bucket()
        client = self._client_or_raise()
        try:
            client.put_object(
                self.settings.minio_bucket_name,
                object_key,
                io.BytesIO(data),
                length=len(data),
                content_type=content_type or "application/octet-stream",
            )
            return object_key
        except Exception as exc:
            raise UpstreamServiceError(
                f"写入 MinIO 失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="minio_error",
            ) from exc

    def get_bytes(self, object_key: str) -> bytes:
        client = self._client_or_raise()
        response: Any = None
        try:
            response = client.get_object(self.settings.minio_bucket_name, object_key)
            return response.read()
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}:
                raise UpstreamServiceError(
                    "MinIO 中找不到对应的原始文件。", status_code=404, code="object_not_found"
                ) from exc
            raise UpstreamServiceError(
                f"读取 MinIO 失败：{exc.code}: {str(exc)[:300]}",
                status_code=502,
                code="minio_error",
            ) from exc
        except Exception as exc:
            raise UpstreamServiceError(
                f"读取 MinIO 失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="minio_error",
            ) from exc
        finally:
            if response is not None:
                try:
                    response.close()
                    response.release_conn()
                except Exception:
                    pass

    def delete_object(self, object_key: str) -> None:
        client = self._client_or_raise()
        try:
            client.remove_object(self.settings.minio_bucket_name, object_key)
        except Exception as exc:
            raise UpstreamServiceError(
                f"删除 MinIO 对象失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="minio_error",
            ) from exc

    def health(self) -> tuple[bool, str]:
        try:
            self._client_or_raise().bucket_exists(self.settings.minio_bucket_name)
            return True, "ok"
        except Exception as exc:  # pragma: no cover - live service
            return False, f"{type(exc).__name__}: {exc}"
