from __future__ import annotations

import asyncio

import httpx
from openai import BadRequestError

from app.database import session_scope
from app.models import Conversation
from app.schemas import ChatRequest
from app.services.chat_service import ChatService
from app.services.errors import UpstreamServiceError
from app.services.openai_service import _describe_openai_error


def test_bad_request_is_classified_as_400_for_tool_fallback():
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    response = httpx.Response(400, request=request)
    error = BadRequestError("tools are not supported by this model", response=response, body=None)
    message, status = _describe_openai_error(error)
    assert status == 400
    assert "请求参数错误" in message


class ToolsUnsupportedAI:
    def __init__(self):
        self.tool_attempts = 0
        self.plain_attempts = 0

    async def resolve_model(self, requested=None):
        return requested or "plain-model"

    async def stream_round(self, messages, model, **kwargs):
        if kwargs.get("tools"):
            self.tool_attempts += 1
            raise UpstreamServiceError("tools unsupported", status_code=400, code="openai_error")
        self.plain_attempts += 1
        yield {"type": "delta", "content": "已降级为普通回答"}
        yield {
            "type": "round_complete",
            "content": "已降级为普通回答",
            "reasoning": "",
            "tool_calls": [],
            "finish_reason": "stop",
            "usage": {"total_tokens": 4},
        }


def test_chat_service_falls_back_once_when_model_rejects_tools(isolated_settings):
    with session_scope() as db:
        conversation = Conversation(title="新对话", model="plain-model", use_knowledge_base=False, enable_tools=True)
        db.add(conversation)
        db.flush()
        conversation_id = conversation.id
    ai = ToolsUnsupportedAI()
    service = ChatService(isolated_settings, ai, rag=None)

    async def run():
        ctx = await service.prepare_new_message(
            ChatRequest(conversation_id=conversation_id, message="hello", enable_tools=True)
        )
        return [event async for event in service.stream_turn(ctx)]

    events = asyncio.run(run())
    assert ai.tool_attempts == 1
    assert ai.plain_attempts == 1
    assert any(event.get("type") == "tool_status" and event.get("status") == "fallback" for event in events)
    assert events[-1]["message"]["content"] == "已降级为普通回答"
