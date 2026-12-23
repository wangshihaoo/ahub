"""Deterministic OpenAI-compatible stub used only for local end-to-end tests.

It intentionally implements just enough of /v1/models and /v1/chat/completions
(streaming + tool calls) to exercise the real OpenAI SDK and FastAPI SSE path.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI(title="AHub fake OpenAI-compatible provider")


def _chunk(model: str, delta: dict[str, Any], finish_reason: str | None = None, usage: dict | None = None) -> str:
    payload: dict[str, Any] = {
        "id": "chatcmpl-ahub-stub",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}] if usage is None else [],
    }
    if usage is not None:
        payload["usage"] = usage
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


@app.get("/v1/models")
async def models():
    return {
        "object": "list",
        "data": [
            {"id": "zeta-local-chat", "object": "model", "created": 1700000000, "owned_by": "local-z"},
            {"id": "alpha-local-reasoner", "object": "model", "created": 1700000001, "owned_by": "local-a"},
        ],
    }


@app.post("/v1/chat/completions")
async def completions(request: Request):
    body = await request.json()
    model = str(body.get("model") or "alpha-local-reasoner")
    messages = body.get("messages") or []
    has_tool_result = any(item.get("role") == "tool" for item in messages)
    tools = body.get("tools") or []

    async def stream():
        yield _chunk(model, {"role": "assistant", "reasoning_content": "先判断是否需要调用工具。"})
        await asyncio.sleep(0.08)
        if tools and not has_tool_result:
            yield _chunk(
                model,
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_calc_demo",
                            "type": "function",
                            "function": {"name": "calculator", "arguments": ""},
                        }
                    ]
                },
            )
            yield _chunk(
                model,
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "function": {"arguments": "{\"expression\":\"(1250*38.6)/7\"}"},
                        }
                    ]
                },
            )
            yield _chunk(model, {}, finish_reason="tool_calls")
            yield "data: [DONE]\n\n"
            return
        if has_tool_result:
            tool_content = next(item.get("content", "") for item in reversed(messages) if item.get("role") == "tool")
            answer_parts = ["工具返回 ", tool_content.strip(), "，因此计算完成。"]
        else:
            answer_parts = ["这是来自本地模拟模型的流式回答。", " 已收到：", str(messages[-1].get("content", ""))[:120]]
        for part in answer_parts:
            yield _chunk(model, {"content": part})
            await asyncio.sleep(0.08)
        yield _chunk(model, {}, finish_reason="stop")
        yield _chunk(model, {}, usage={"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21})
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=9999, log_level="warning")
