"""Chat image upload, paste persistence and download."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response

from app.config import Settings
from app.deps import get_settings_dep
from app.services.chat_attachments import ChatAttachmentStore
from app.services.errors import AppServiceError, ValidationError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat/attachments", tags=["chat-attachments"])


def _store(settings: Settings) -> ChatAttachmentStore:
    return ChatAttachmentStore(settings)


@router.post("")
async def upload_chat_attachment(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings_dep),
):
    try:
        data = await file.read()
        return _store(settings).save_image(
            data,
            filename=file.filename or "image.png",
            content_type=file.content_type,
        )
    except AppServiceError:
        raise
    except Exception as exc:
        logger.exception("Uploading chat image failed")
        raise ValidationError(f"上传图片失败：{type(exc).__name__}: {str(exc)[:300]}") from exc
    finally:
        await file.close()


@router.get("/{attachment_id}")
def download_chat_attachment(attachment_id: str, settings: Settings = Depends(get_settings_dep)):
    try:
        meta, data = _store(settings).get_bytes(attachment_id)
        return Response(
            content=data,
            media_type=meta.get("mime_type") or "application/octet-stream",
            headers={"Cache-Control": "private, max-age=3600"},
        )
    except AppServiceError:
        raise
    except Exception as exc:
        logger.exception("Reading chat image failed")
        raise ValidationError(f"读取图片失败：{type(exc).__name__}: {str(exc)[:300]}") from exc
