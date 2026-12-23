"""OpenAI SDK integration for the main chat/agent loop."""

from __future__ import annotations

import logging
from typing import Any, AsyncIterator

from openai import (
    APIConnectionError,
    APIStatusError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    PermissionDeniedError,
    RateLimitError,
)

from app.config import Settings
from app.services.errors import ServiceNotConfigured, UpstreamServiceError

logger = logging.getLogger(__name__)


def _describe_openai_error(exc: Exception) -> tuple[str, int]:
    if isinstance(exc, AuthenticationError):
        return ("OpenAI API Key 无效或已失效，请检查 .env 中的 OPENAI_API_KEY。", 401)
    if isinstance(exc, PermissionDeniedError):
        return ("当前 OpenAI API Key 没有访问该模型/接口的权限。", 403)
    if isinstance(exc, RateLimitError):
        return ("OpenAI 接口触发限流或余额不足，请稍后重试并检查账户额度。", 429)
    if isinstance(exc, APIConnectionError):
        return ("无法连接 OpenAI 兼容接口，请检查网络和 OPENAI_BASE_URL。", 502)
    if isinstance(exc, APIStatusError):
        detail = getattr(exc, "message", None) or str(exc)
        return (f"OpenAI 接口返回错误（HTTP {exc.status_code}）：{detail[:600]}", 502)
    if isinstance(exc, BadRequestError):  # pragma: no cover - covered by APIStatusError order
        return (f"OpenAI 请求参数错误：{str(exc)[:600]}", 400)
    return (f"OpenAI 调用失败：{type(exc).__name__}: {str(exc)[:600]}", 502)


class OpenAIService:
    """Small async wrapper that normalizes streaming chunks for the agent loop."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: AsyncOpenAI | None = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.openai_api_key.strip())

    def _client_or_raise(self) -> AsyncOpenAI:
        if not self.configured:
            raise ServiceNotConfigured(
                "OPENAI_API_KEY 尚未配置。请在项目根目录的 .env 文件中填写 OPENAI_API_KEY 后重试。"
            )
        if self._client is None:
            kwargs: dict[str, Any] = {
                "api_key": self.settings.openai_api_key.strip(),
                "timeout": self.settings.openai_timeout_seconds,
                "max_retries": self.settings.openai_max_retries,
            }
            if self.settings.openai_base_url.strip():
                kwargs["base_url"] = self.settings.openai_base_url.strip()
            self._client = AsyncOpenAI(**kwargs)
        return self._client

    async def list_models(self) -> list[dict[str, Any]]:
        client = self._client_or_raise()
        try:
            page = await client.models.list()
            models = [
                {
                    "id": str(model.id),
                    "owned_by": getattr(model, "owned_by", None),
                    "created": getattr(model, "created", None),
                }
                for model in page.data
            ]
        except Exception as exc:  # external service boundary
            message, status = _describe_openai_error(exc)
            raise UpstreamServiceError(message, status_code=status, code="openai_error") from exc
        models.sort(key=lambda item: item["id"])
        return models

    async def resolve_model(self, requested: str | None = None) -> str:
        if requested and requested.strip():
            return requested.strip()
        if self.settings.openai_default_model.strip():
            return self.settings.openai_default_model.strip()
        models = await self.list_models()
        if not models:
            raise UpstreamServiceError("当前 API Key 未返回任何可用模型。", status_code=502)
        return models[0]["id"]

    async def stream_round(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield normalized delta/reasoning events then one round_complete event."""

        client = self._client_or_raise()
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        try:
            # OpenAI-compatible gateways differ in support for stream_options,
            # max_tokens and temperature (especially reasoning models). Retry a
            # 400 only when the error names a field we can safely adapt.
            stream = None
            last_bad_request: BadRequestError | None = None
            for _ in range(4):
                try:
                    stream = await client.chat.completions.create(**kwargs)
                    break
                except BadRequestError as exc:
                    last_bad_request = exc
                    detail = str(exc).lower()
                    changed = False
                    if "stream_options" in kwargs and "stream_options" in detail:
                        kwargs.pop("stream_options", None)
                        changed = True
                    elif "max_tokens" in kwargs and (
                        "max_tokens" in detail or "max_completion_tokens" in detail
                    ):
                        kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
                        changed = True
                    elif "temperature" in kwargs and "temperature" in detail:
                        kwargs.pop("temperature", None)
                        changed = True
                    if not changed:
                        raise
            if stream is None:
                raise last_bad_request or BadRequestError("OpenAI request adaptation failed")
        except Exception as exc:  # external service boundary
            message, status = _describe_openai_error(exc)
            raise UpstreamServiceError(message, status_code=status, code="openai_error") from exc

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_call_parts: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        usage: dict[str, Any] = {}
        try:
            async for chunk in stream:
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    if hasattr(chunk_usage, "model_dump"):
                        usage.update(chunk_usage.model_dump(exclude_none=True))
                    elif isinstance(chunk_usage, dict):
                        usage.update(chunk_usage)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                delta = getattr(choice, "delta", None)
                if delta is not None:
                    reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if reasoning:
                        text = str(reasoning)
                        reasoning_parts.append(text)
                        yield {"type": "reasoning", "content": text}
                    text = getattr(delta, "content", None)
                    if text:
                        text = str(text)
                        content_parts.append(text)
                        yield {"type": "delta", "content": text}
                    for tc in getattr(delta, "tool_calls", None) or []:
                        index = int(getattr(tc, "index", 0) or 0)
                        entry = tool_call_parts.setdefault(
                            index,
                            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        tc_id = getattr(tc, "id", None)
                        if tc_id:
                            entry["id"] = str(tc_id)
                        fn = getattr(tc, "function", None)
                        if fn is not None:
                            name = getattr(fn, "name", None)
                            args = getattr(fn, "arguments", None)
                            if name:
                                entry["function"]["name"] += str(name)
                            if args:
                                entry["function"]["arguments"] += str(args)
                if getattr(choice, "finish_reason", None):
                    finish_reason = str(choice.finish_reason)
        except Exception as exc:  # external service boundary during stream
            message, status = _describe_openai_error(exc)
            raise UpstreamServiceError(message, status_code=status, code="openai_stream_error") from exc

        tool_calls = []
        for index in sorted(tool_call_parts):
            entry = tool_call_parts[index]
            if entry["function"]["name"]:
                if not entry["id"]:
                    entry["id"] = f"call_{index}"
                tool_calls.append(entry)
        yield {
            "type": "round_complete",
            "content": "".join(content_parts),
            "reasoning": "".join(reasoning_parts),
            "tool_calls": tool_calls,
            "finish_reason": finish_reason,
            "usage": usage,
        }
