"""Credential-free agent tools exposed through OpenAI function calling."""

from __future__ import annotations

import ast
import ipaddress
import json
import math
import operator
import re
import socket
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio
import httpx
from bs4 import BeautifulSoup

from app.config import Settings
from app.services.errors import AppServiceError, ValidationError
from app.services.local_fs import list_workspace_entries, read_workspace_file, search_workspace_files

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 AHub/1.0"
)


class ToolInputError(ValueError):
    pass


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS: dict[str, Any] = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "log10": math.log10,
    "ln": math.log,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "min": min,
    "max": max,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _eval_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval_ast(node.left), _eval_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ToolInputError("指数过大")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_ast(node.operand))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        if node.keywords:
            raise ToolInputError("数学函数不支持关键字参数")
        return float(_FUNCS[node.func.id](*[_eval_ast(arg) for arg in node.args]))
    raise ToolInputError("表达式包含不允许的语法")


def safe_calculator(expression: str) -> str:
    expr = expression.strip().replace("^", "**")
    if not expr:
        raise ToolInputError("expression 不能为空")
    if len(expr) > 500:
        raise ToolInputError("表达式过长")
    try:
        tree = ast.parse(expr, mode="eval")
        value = _eval_ast(tree)
    except ToolInputError:
        raise
    except Exception as exc:
        raise ToolInputError(f"无法计算表达式：{exc}") from exc
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ToolInputError("计算结果不是有限数值")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return f"{value:.12g}"


_LENGTH = {"mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0, "in": 0.0254, "ft": 0.3048, "yd": 0.9144, "mi": 1609.344}
_MASS = {"mg": 0.001, "g": 1.0, "kg": 1000.0, "lb": 453.59237, "oz": 28.349523125}


def convert_unit(value: float, from_unit: str, to_unit: str) -> str:
    source, target = from_unit.strip().lower(), to_unit.strip().lower()
    temps = {"c", "f", "k", "celsius", "fahrenheit", "kelvin"}
    if source in temps and target in temps:
        s = {"celsius": "c", "fahrenheit": "f", "kelvin": "k"}.get(source, source)
        t = {"celsius": "c", "fahrenheit": "f", "kelvin": "k"}.get(target, target)
        if s == "c":
            celsius = value
        elif s == "f":
            celsius = (value - 32) * 5 / 9
        else:
            celsius = value - 273.15
        if t == "c":
            out = celsius
        elif t == "f":
            out = celsius * 9 / 5 + 32
        else:
            out = celsius + 273.15
        return f"{value:g} {from_unit} = {out:.6g} {to_unit}"
    for table in (_LENGTH, _MASS):
        if source in table and target in table:
            out = value * table[source] / table[target]
            return f"{value:g} {from_unit} = {out:.8g} {to_unit}"
    raise ToolInputError(f"不支持的单位换算：{from_unit} -> {to_unit}")


def current_time(timezone_name: str = "Asia/Shanghai") -> str:
    try:
        tz = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ToolInputError(f"未知时区：{timezone_name}") from exc
    now = datetime.now(tz)
    weekday = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"][now.weekday()]
    return f"{now.isoformat(timespec='seconds')}（{timezone_name}，{weekday}）"


def _validate_public_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ToolInputError("只允许 http/https 公网 URL")
    host = parsed.hostname
    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(".localhost"):
        raise ToolInputError("不允许访问本机或内网地址")
    try:
        literal = ipaddress.ip_address(host)
        addresses = [literal]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ToolInputError(f"域名解析失败：{host}") from exc
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0]))
            except ValueError:
                continue
    for address in addresses:
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            raise ToolInputError("为安全起见，fetch_url 禁止访问回环、内网、链路本地或保留地址")
    return url.strip()


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True))
    return f"标题：{title}\n\n{text}" if title else text


class ToolExecutor:
    def __init__(
        self,
        settings: Settings,
        *,
        rag_service=None,
        include_knowledge: bool = True,
        memory_saver=None,
        workspace_root: str | None = None,
    ):
        self.settings = settings
        self.rag_service = rag_service
        self.include_knowledge = include_knowledge
        self.memory_saver = memory_saver
        self.workspace_root = (workspace_root or "").strip() or None

    def schemas(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": "calculator",
                    "description": "精确计算数学表达式。支持 + - * / ** %、括号、sqrt/sin/cos/log/round 等函数，以及 pi/e 常量。",
                    "parameters": {
                        "type": "object",
                        "properties": {"expression": {"type": "string", "description": "要计算的数学表达式，例如 (123*456)/789"}},
                        "required": ["expression"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_current_time",
                    "description": "获取指定 IANA 时区的当前日期、时间和星期。",
                    "parameters": {
                        "type": "object",
                        "properties": {"timezone": {"type": "string", "description": "IANA 时区名，默认 Asia/Shanghai"}},
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "unit_convert",
                    "description": "换算常见长度、质量、温度单位（mm/cm/m/km/in/ft/yd/mi、mg/g/kg/lb/oz、C/F/K）。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "number"},
                            "from_unit": {"type": "string"},
                            "to_unit": {"type": "string"},
                        },
                        "required": ["value", "from_unit", "to_unit"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "使用免 API Key 的 DuckDuckGo HTML 搜索公开网页，返回标题、链接和摘要。需要实时信息时使用。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "搜索关键词"},
                            "max_results": {"type": "integer", "minimum": 1, "maximum": 8, "default": 5},
                        },
                        "required": ["query"],
                        "additionalProperties": False,
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "fetch_url",
                    "description": "读取一个公开 http/https 网页的正文文本。禁止访问内网、回环和保留 IP 地址；适合在 web_search 后精读来源。",
                    "parameters": {
                        "type": "object",
                        "properties": {"url": {"type": "string"}},
                        "required": ["url"],
                        "additionalProperties": False,
                    },
                },
            },
        ]
        if self.memory_saver is not None:
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "save_memory",
                        "description": (
                            "把用户明确希望长期记住的偏好、背景或个人事实写入本地记忆库。"
                            "仅在用户明确要求记住，或明确陈述应跨对话保留的偏好时调用；不要保存密码、API Key、令牌等敏感凭据。"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "content": {"type": "string", "description": "简洁、独立成句的长期记忆"},
                                "category": {
                                    "type": "string",
                                    "description": "preference | profile | fact | instruction，默认 preference",
                                },
                            },
                            "required": ["content"],
                            "additionalProperties": False,
                        },
                    },
                }
            )
        if self.workspace_root:
            tools.extend(
                [
                    {
                        "type": "function",
                        "function": {
                            "name": "list_workspace_files",
                            "description": "列出当前项目（本地文件夹工作空间）中的文件和子目录。路径相对于项目根目录。",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "relative_path": {
                                        "type": "string",
                                        "description": "相对项目根目录的路径，默认 .",
                                    }
                                },
                                "additionalProperties": False,
                            },
                        },
                    },
                    {
                        "type": "function",
                        "function": {
                            "name": "read_workspace_file",
                            "description": "读取当前项目文件夹中的文本文件内容。只能访问该工作空间内部路径。",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "relative_path": {"type": "string", "description": "相对项目根目录的文件路径"}
                                },
                                "required": ["relative_path"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    {
                        "type": "function",
                        "function": {
                            "name": "search_workspace_files",
                            "description": "按文件名在当前项目文件夹中搜索文件。",
                            "parameters": {
                                "type": "object",
                                "properties": {"query": {"type": "string", "description": "文件名关键词"}},
                                "required": ["query"],
                                "additionalProperties": False,
                            },
                        },
                    },
                ]
            )
        if self.include_knowledge:
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "search_local_knowledge",
                        "description": "按需检索本地知识库（阿里云百炼 Embedding + Rerank），返回相关文档切片与来源。",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "query": {"type": "string"},
                                "top_k": {"type": "integer", "minimum": 1, "maximum": 15, "default": 5},
                            },
                            "required": ["query"],
                            "additionalProperties": False,
                        },
                    },
                }
            )
        return tools

    def tool_infos(self) -> list[dict[str, Any]]:
        return [
            {
                "name": item["function"]["name"],
                "description": item["function"]["description"],
                "parameters": item["function"]["parameters"],
                "enabled": True,
            }
            for item in self.schemas()
        ]

    async def execute(self, name: str, arguments: str | dict[str, Any]) -> str:
        try:
            if isinstance(arguments, str):
                args = json.loads(arguments) if arguments.strip() else {}
            elif isinstance(arguments, dict):
                args = arguments
            else:
                raise ToolInputError("工具参数必须是 JSON 对象")
            if not isinstance(args, dict):
                raise ToolInputError("工具参数必须是 JSON 对象")
            if name == "calculator":
                result = safe_calculator(str(args.get("expression", "")))
            elif name == "get_current_time":
                result = current_time(str(args.get("timezone") or "Asia/Shanghai"))
            elif name == "unit_convert":
                result = convert_unit(
                    float(args.get("value")), str(args.get("from_unit", "")), str(args.get("to_unit", ""))
                )
            elif name == "web_search":
                result = await self.web_search(
                    str(args.get("query", "")), int(args.get("max_results", 5) or 5)
                )
            elif name == "fetch_url":
                result = await self.fetch_url(str(args.get("url", "")))
            elif name == "search_local_knowledge":
                result = await self.search_local_knowledge(
                    str(args.get("query", "")), int(args.get("top_k", 5) or 5)
                )
            elif name == "save_memory":
                if self.memory_saver is None:
                    raise ToolInputError("长期记忆服务未启用")
                result = await self.memory_saver(
                    str(args.get("content", "")), str(args.get("category") or "preference")
                )
            elif name == "list_workspace_files":
                result = self._list_workspace_files(str(args.get("relative_path") or "."))
            elif name == "read_workspace_file":
                result = self._read_workspace_file(str(args.get("relative_path") or ""))
            elif name == "search_workspace_files":
                result = self._search_workspace_files(str(args.get("query") or ""))
            else:
                return json.dumps({"ok": False, "error": f"未知工具：{name}"}, ensure_ascii=False)
            return str(result)[: self.settings.tool_result_max_chars]
        except (ToolInputError, AppServiceError, ValidationError) as exc:
            message = getattr(exc, "message", None) or str(exc)
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)
        except Exception as exc:  # tool boundary: let the model recover
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}"}, ensure_ascii=False)

    async def web_search(self, query: str, max_results: int = 5) -> str:
        query = query.strip()
        if not query:
            raise ToolInputError("query 不能为空")
        max_results = max(1, min(max_results, 8))
        try:
            async with httpx.AsyncClient(timeout=self.settings.fetch_url_timeout_seconds, follow_redirects=True) as client:
                response = await client.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": query},
                    headers={"User-Agent": USER_AGENT},
                )
                response.raise_for_status()
                soup = BeautifulSoup(response.text, "html.parser")
        except Exception as exc:
            raise ToolInputError(f"网页搜索失败：{type(exc).__name__}: {str(exc)[:300]}") from exc
        results = []
        for block in soup.select(".result"):
            link = block.select_one(".result__a")
            if link is None:
                continue
            href = link.get("href", "")
            if "uddg=" in href:
                try:
                    parsed = parse_qs(urlsplit(href).query)
                    href = parsed.get("uddg", [href])[0]
                except Exception:
                    pass
            title = link.get_text(" ", strip=True)
            snippet_el = block.select_one(".result__snippet")
            snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
            if title and href:
                results.append({"title": title, "url": href, "snippet": snippet})
            if len(results) >= max_results:
                break
        if not results:
            return json.dumps({"ok": False, "error": "未找到搜索结果，或搜索服务暂时不可用"}, ensure_ascii=False)
        return json.dumps({"ok": True, "query": query, "results": results}, ensure_ascii=False)

    async def fetch_url(self, url: str) -> str:
        current = _validate_public_url(url)
        timeout = self.settings.fetch_url_timeout_seconds
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/json,text/plain;q=0.9,*/*;q=0.5"}
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                for _ in range(4):
                    await anyio.to_thread.run_sync(lambda: _validate_public_url(current))
                    async with client.stream("GET", current, headers=headers) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location:
                                raise ToolInputError("网页重定向缺少 Location")
                            current = urljoin(current, location)
                            _validate_public_url(current)
                            continue
                        response.raise_for_status()
                        content_type = response.headers.get("content-type", "")
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in response.aiter_bytes():
                            chunks.append(chunk)
                            size += len(chunk)
                            if size >= self.settings.fetch_url_max_bytes:
                                break
                        raw = b"".join(chunks)[: self.settings.fetch_url_max_bytes]
                        if "html" in content_type or b"<html" in raw[:500].lower():
                            text = _html_to_text(raw.decode("utf-8", errors="replace"))
                        else:
                            text = raw.decode("utf-8", errors="replace")
                        return text[:6000]
                raise ToolInputError("网页重定向次数过多")
        except ToolInputError:
            raise
        except Exception as exc:
            raise ToolInputError(f"网页读取失败：{type(exc).__name__}: {str(exc)[:300]}") from exc

    def _require_workspace(self) -> str:
        if not self.workspace_root:
            raise ToolInputError("当前对话没有绑定本地项目文件夹")
        return self.workspace_root

    def _list_workspace_files(self, relative_path: str) -> str:
        payload = list_workspace_entries(self._require_workspace(), relative_path)
        return json.dumps({"ok": True, **payload}, ensure_ascii=False)

    def _read_workspace_file(self, relative_path: str) -> str:
        if not relative_path.strip():
            raise ToolInputError("relative_path 不能为空")
        payload = read_workspace_file(self._require_workspace(), relative_path)
        return json.dumps({"ok": True, **payload}, ensure_ascii=False)

    def _search_workspace_files(self, query: str) -> str:
        payload = search_workspace_files(self._require_workspace(), query)
        return json.dumps({"ok": True, **payload}, ensure_ascii=False)

    async def search_local_knowledge(self, query: str, top_k: int = 5) -> str:
        if self.rag_service is None:
            raise ToolInputError("本地知识库服务未启用")
        query = query.strip()
        if not query:
            raise ToolInputError("query 不能为空")
        top_k = max(1, min(top_k, 15))
        hits, reranked = await self.rag_service.retrieve(query, top_k=top_k, use_rerank=True)
        context, citations = self.rag_service.build_context(hits)
        if not hits:
            return json.dumps({"ok": True, "message": "本地知识库没有检索到相关内容"}, ensure_ascii=False)
        return json.dumps(
            {"ok": True, "reranked": reranked, "citations": citations, "context": context},
            ensure_ascii=False,
        )
