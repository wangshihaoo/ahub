"""Server-Sent Events helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from app.services.errors import AppServiceError

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def encode_sse(event: dict[str, Any]) -> str:
    return "data: " + json.dumps(event, ensure_ascii=False, default=str, separators=(",", ":")) + "\n\n"


async def sse_stream(generator: AsyncIterator[dict[str, Any]]) -> AsyncIterator[str]:
    try:
        async for event in generator:
            yield encode_sse(event)
    except asyncio.CancelledError:
        raise
    except GeneratorExit:
        raise
    except AppServiceError as exc:
        yield encode_sse({"type": "error", "code": exc.code, "message": exc.message})
    except Exception as exc:  # keep the SSE contract for unexpected failures
        yield encode_sse(
            {"type": "error", "code": "stream_error", "message": f"{type(exc).__name__}: {str(exc)[:500]}"}
        )
    finally:
        with contextlib.suppress(Exception):
            await generator.aclose()
