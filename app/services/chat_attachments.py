"""Local disk storage for chat image attachments."""

from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path

from app.config import Settings
from app.models import new_id
from app.services.errors import NotFoundError, ValidationError

ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def _sniff_image_type(data: bytes, declared: str | None) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    declared_type = (declared or "").split(";")[0].strip().lower()
    if declared_type in ALLOWED_IMAGE_TYPES:
        return "image/jpeg" if declared_type == "image/jpg" else declared_type
    raise ValidationError("仅支持 JPEG / PNG / GIF / WEBP 图片")


class ChatAttachmentStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = Path(settings.chat_attachments_dir)

    def _ensure_root(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def _paths(self, attachment_id: str) -> tuple[Path, Path]:
        safe_id = "".join(ch for ch in attachment_id if ch.isalnum())
        if not safe_id or safe_id != attachment_id:
            raise ValidationError("附件编号无效")
        root = self._ensure_root()
        return root / f"{safe_id}.bin", root / f"{safe_id}.json"

    def save_image(self, data: bytes, *, filename: str, content_type: str | None) -> dict:
        if not data:
            raise ValidationError("图片内容为空")
        if len(data) > self.settings.max_chat_image_bytes:
            raise ValidationError(f"图片超过 {self.settings.max_chat_image_bytes // (1024 * 1024)} MB 上限")
        mime = _sniff_image_type(data, content_type)
        attachment_id = new_id()
        blob_path, meta_path = self._paths(attachment_id)
        safe_name = (filename or f"image{ALLOWED_IMAGE_TYPES[mime]}").replace("\\", "/").split("/")[-1][:240]
        meta = {
            "id": attachment_id,
            "filename": safe_name or f"image{ALLOWED_IMAGE_TYPES[mime]}",
            "mime_type": mime,
            "size_bytes": len(data),
            "kind": "image",
            "url": f"/api/chat/attachments/{attachment_id}",
        }
        blob_path.write_bytes(data)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return meta

    def get_meta(self, attachment_id: str) -> dict:
        blob_path, meta_path = self._paths(attachment_id)
        if not blob_path.exists() or not meta_path.exists():
            raise NotFoundError("图片附件不存在或已被删除")
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise NotFoundError("图片附件元数据损坏") from exc

    def get_bytes(self, attachment_id: str) -> tuple[dict, bytes]:
        meta = self.get_meta(attachment_id)
        blob_path, _ = self._paths(attachment_id)
        return meta, blob_path.read_bytes()

    def to_data_url(self, attachment_id: str) -> str:
        meta, data = self.get_bytes(attachment_id)
        mime = meta.get("mime_type") or mimetypes.guess_type(meta.get("filename") or "")[0] or "image/png"
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def resolve_many(self, attachment_ids: list[str]) -> list[dict]:
        if len(attachment_ids) > self.settings.max_chat_images_per_message:
            raise ValidationError(f"每条消息最多附带 {self.settings.max_chat_images_per_message} 张图片")
        resolved: list[dict] = []
        seen: set[str] = set()
        for attachment_id in attachment_ids:
            if attachment_id in seen:
                continue
            seen.add(attachment_id)
            resolved.append(self.get_meta(attachment_id))
        return resolved
