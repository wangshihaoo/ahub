"""Streaming chat endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.deps import get_chat_service
from app.schemas import ChatRequest
from app.services.chat_service import ChatService
from app.api.sse import SSE_HEADERS, sse_stream

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.post("")
async def chat(
    payload: ChatRequest,
    service: ChatService = Depends(get_chat_service),
):
    ctx = await service.prepare_new_message(payload)
    return StreamingResponse(
        sse_stream(service.stream_turn(ctx)),
        media_type="text/event-stream; charset=utf-8",
        headers=SSE_HEADERS,
    )
