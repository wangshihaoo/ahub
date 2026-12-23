from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.database import session_scope
from app.models import Conversation, Memory, Message, Project, UserPreference, utcnow
from app.schemas import ChatRequest, EditMessageRequest, RegenerateRequest
from app.services.bailian import extract_json_object
from app.services.chat_service import ChatService
from app.services.document_processing import ParsedPage, chunk_pages, extract_pages
from app.services.errors import AppServiceError, ServiceNotConfigured
from app.services.extraction import canonical_entity_id, extract_graph_from_chunks
from app.services.openai_service import OpenAIService
from app.services.rag import RagService
from app.services.tools import (
    ToolExecutor,
    ToolInputError,
    convert_unit,
    current_time,
    safe_calculator,
)


class FakeModels:
    async def list(self):
        return SimpleNamespace(
            data=[
                SimpleNamespace(id="z-model", owned_by="vendor-z", created=2),
                SimpleNamespace(id="a-model", owned_by="vendor-a", created=1),
            ]
        )


class FakeCompletions:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)

        async def stream():
            yield SimpleNamespace(
                usage=None,
                choices=[
                    SimpleNamespace(
                        finish_reason=None,
                        delta=SimpleNamespace(
                            content=None,
                            reasoning_content="先分析",
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id="call_1",
                                    function=SimpleNamespace(name="calc", arguments='{"x":'),
                                )
                            ],
                        ),
                    )
                ],
            )
            yield SimpleNamespace(
                usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                choices=[
                    SimpleNamespace(
                        finish_reason="tool_calls",
                        delta=SimpleNamespace(
                            content="答案是 ",
                            reasoning=None,
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id=None,
                                    function=SimpleNamespace(name=None, arguments=" 2}"),
                                )
                            ],
                        ),
                    )
                ],
            )

        return stream()


class FakeOpenAIClient:
    def __init__(self):
        self.models = FakeModels()
        self.completions = FakeCompletions()
        self.chat = SimpleNamespace(completions=self.completions)


def test_openai_service_requires_key_and_lists_all_models(isolated_settings):
    service = OpenAIService(isolated_settings)
    with pytest.raises(ServiceNotConfigured):
        asyncio.run(service.list_models())
    isolated_settings.openai_api_key = "test-key"
    service._client = FakeOpenAIClient()
    models = asyncio.run(service.list_models())
    assert [item["id"] for item in models] == ["a-model", "z-model"]
    assert models[0]["owned_by"] == "vendor-a"


def test_openai_stream_accumulates_deltas_reasoning_and_tool_arguments(isolated_settings):
    isolated_settings.openai_api_key = "test-key"
    service = OpenAIService(isolated_settings)
    client = FakeOpenAIClient()
    service._client = client

    async def collect():
        return [
            event
            async for event in service.stream_round(
                [{"role": "user", "content": "hi"}],
                "test-model",
                tools=[{"type": "function", "function": {"name": "calc"}}],
                temperature=0.2,
                max_tokens=100,
            )
        ]

    events = asyncio.run(collect())
    assert events[0] == {"type": "reasoning", "content": "先分析"}
    assert events[1] == {"type": "delta", "content": "答案是 "}
    done = events[-1]
    assert done["type"] == "round_complete"
    assert done["content"] == "答案是 "
    assert done["reasoning"] == "先分析"
    assert done["finish_reason"] == "tool_calls"
    assert done["tool_calls"][0]["id"] == "call_1"
    assert done["tool_calls"][0]["function"]["arguments"] == '{"x": 2}'
    assert done["usage"]["total_tokens"] == 5
    sent = client.completions.calls[0]
    assert sent["stream_options"] == {"include_usage": True}
    assert sent["temperature"] == 0.2
    assert sent["tools"][0]["function"]["name"] == "calc"


class FakeAsyncBailian:
    def __init__(self, *, fail_rerank=False):
        self.fail_rerank = fail_rerank
        self.rerank_args = None

    async def embed_texts(self, texts):
        return [[0.1, 0.2] for _ in texts]

    async def rerank(self, query, documents, *, top_n=None):
        self.rerank_args = (query, list(documents), top_n)
        if self.fail_rerank:
            raise AppServiceError("rerank unavailable", status_code=502, code="test")
        return [{"index": 2, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.4}]


class FakeVectorStore:
    def __init__(self):
        self.last_limit = None

    def search(self, query_vector, *, knowledge_base_id="default", limit=10):
        assert query_vector == [0.1, 0.2]
        assert knowledge_base_id == "kb"
        self.last_limit = limit
        return [
            {
                "chunk_id": f"c{i}",
                "document_id": "d1",
                "filename": "doc.md",
                "content": f"content-{i}",
                "score": 0.1 * (i + 1),
                "score_type": "vector",
                "chunk_index": i,
                "page_start": 1,
                "page_end": 1,
                "knowledge_base_id": "kb",
            }
            for i in range(4)
        ]


def test_rag_reranks_to_configured_top_n_and_builds_citations(isolated_settings):
    isolated_settings.milvus_vector_dim = 2
    isolated_settings.rag_rerank_top_n = 1
    isolated_settings.rag_candidate_multiplier = 3
    bailian = FakeAsyncBailian()
    vector_store = FakeVectorStore()
    rag = RagService(isolated_settings, bailian, vector_store)
    hits, reranked = asyncio.run(
        rag.retrieve("问题", top_k=3, knowledge_base_id="kb", use_rerank=True)
    )
    assert reranked is True
    assert vector_store.last_limit == 9
    assert bailian.rerank_args[2] == 1
    assert len(hits) == 1
    assert hits[0]["chunk_id"] == "c2"
    assert hits[0]["score_type"] == "rerank"
    context, citations = rag.build_context(hits)
    assert "doc.md" in context and "content-2" in context
    assert citations[0]["chunk_id"] == "c2"
    assert citations[0]["page_start"] == 1


def test_rag_falls_back_to_vector_scores_when_rerank_fails(isolated_settings):
    isolated_settings.milvus_vector_dim = 2
    rag = RagService(isolated_settings, FakeAsyncBailian(fail_rerank=True), FakeVectorStore())
    hits, reranked = asyncio.run(rag.retrieve("问题", top_k=2, knowledge_base_id="kb"))
    assert reranked is False
    # Vector stores return nearest-first; this fake keeps insertion order.
    assert [hit["chunk_id"] for hit in hits] == ["c0", "c1"]
    assert all(hit["score_type"] == "vector" for hit in hits)


def test_tool_primitives_and_memory_tool(isolated_settings):
    assert safe_calculator("2 + 3 * 4") == "14"
    assert safe_calculator("sqrt(144)") == "12"
    with pytest.raises(ToolInputError):
        safe_calculator("__import__('os').system('id')")
    with pytest.raises(ToolInputError):
        safe_calculator("2 ** 10000")
    assert "212" in convert_unit(100, "c", "f")
    assert "Asia/Shanghai" in current_time("Asia/Shanghai")
    with pytest.raises(ToolInputError):
        current_time("Invalid/Zone")

    saved = []

    async def memory_saver(content, category):
        saved.append((content, category))
        return '{"ok": true}'

    executor = ToolExecutor(isolated_settings, memory_saver=memory_saver)
    names = {tool["function"]["name"] for tool in executor.schemas()}
    assert {"calculator", "web_search", "fetch_url", "search_local_knowledge", "save_memory"} <= names
    result = asyncio.run(
        executor.execute("save_memory", '{"content":"偏好简洁回答","category":"preference"}')
    )
    assert '"ok": true' in result
    assert saved == [("偏好简洁回答", "preference")]
    unknown = asyncio.run(executor.execute("missing_tool", "{}"))
    assert "未知工具" in unknown


def test_document_extraction_and_overlap_chunking():
    pages = extract_pages("你好，AHub！".encode("utf-8"), "hello.txt", "text/plain")
    assert pages == [ParsedPage(page_number=1, text="你好，AHub！")]
    html_pages = extract_pages(
        b"<html><head><title>T</title><script>bad()</script></head><body><p>Hello</p><p>World</p></body></html>",
        "a.html",
        "text/html",
    )
    assert "Hello" in html_pages[0].text and "World" in html_pages[0].text and "bad()" not in html_pages[0].text
    long_text = "。".join(f"第{i}段内容用于验证重叠切片" for i in range(80))
    drafts = chunk_pages([ParsedPage(page_number=1, text=long_text)], chunk_size=120, chunk_overlap=30)
    assert len(drafts) > 1
    assert [draft.chunk_index for draft in drafts] == list(range(len(drafts)))
    assert all(0 < len(draft.text) <= 120 for draft in drafts)
    assert all(draft.content_hash for draft in drafts)
    # Adjacent windows overlap instead of dropping text at boundaries.
    assert drafts[1].char_start < drafts[0].char_end


def test_extract_json_object_tolerates_fences_and_prose():
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('结果如下：{"entities": [], "relations": []} 完毕') == {
        "entities": [],
        "relations": [],
    }


class FakeSyncBailian:
    def __init__(self):
        self.calls = 0

    def chat_json(self, messages, *, temperature=0.1):
        self.calls += 1
        return {
            "entities": [
                {"name": "AHub", "type": "产品", "description": "本地智能体工作台"},
                {"name": "Milvus", "type": "技术", "description": "向量数据库"},
            ],
            "relations": [
                {"source": "AHub", "target": "Milvus", "type": "uses", "description": "存储切片向量"},
                {"source": "AHub", "target": "不存在", "type": "bad"},
            ],
        }


def test_graph_extraction_keeps_chunk_provenance_and_filters_bad_relations():
    fake = FakeSyncBailian()
    chunks = [
        {"chunk_id": "c1", "content": "AHub 使用 Milvus 存储切片", "filename": "a.md"},
        {"chunk_id": "c2", "content": "AHub 使用 Milvus 存储切片", "filename": "a.md"},
    ]
    entities, relations = extract_graph_from_chunks(
        fake, knowledge_base_id="kb", chunks=chunks, max_chunks=20
    )
    assert fake.calls == 2
    assert len(entities) == 4
    assert {item["chunk_id"] for item in entities} == {"c1", "c2"}
    assert len(relations) == 2
    assert all(rel["type"] == "USES" for rel in relations)
    expected_id = canonical_entity_id("kb", "AHub", "产品")
    assert any(item["id"] == expected_id for item in entities)


class ScriptedAI:
    def __init__(self, scripts, model="fake-model"):
        self.scripts = list(scripts)
        self.model = model
        self.calls = []

    async def resolve_model(self, requested=None):
        return requested or self.model

    async def stream_round(self, messages, model, **kwargs):
        self.calls.append({"messages": [dict(item) for item in messages], "model": model, **kwargs})
        events = self.scripts.pop(0)
        for event in events:
            if event.get("type") == "round_complete":
                if event.get("reasoning"):
                    yield {"type": "reasoning", "content": event["reasoning"]}
                if event.get("content"):
                    yield {"type": "delta", "content": event["content"]}
            yield event


def _round_complete(content="", tool_calls=None, finish_reason="stop", reasoning=""):
    return {
        "type": "round_complete",
        "content": content,
        "reasoning": reasoning,
        "tool_calls": tool_calls or [],
        "finish_reason": finish_reason,
        "usage": {"total_tokens": 10},
    }


def test_chat_turn_injects_workspace_context_and_persists_usage(isolated_settings):
    with session_scope() as db:
        project = Project(name="论文项目", instructions="回答务必给出引用")
        db.add(project)
        db.flush()
        db.add(UserPreference(id="default", custom_instructions="默认使用中文", memory_enabled=True))
        db.add(Memory(content="用户喜欢简洁的代码示例", category="preference"))
        conversation = Conversation(title="旧标题", model="fake-model", project_id=project.id)
        db.add(conversation)
        db.flush()
        conversation_id = conversation.id

    fake_ai = ScriptedAI([[_round_complete("你好，这是回答", reasoning="思考")]])
    service = ChatService(isolated_settings, fake_ai, rag=None)

    async def run():
        ctx = await service.prepare_new_message(
            ChatRequest(conversation_id=conversation_id, message="请介绍这个项目")
        )
        return [event async for event in service.stream_turn(ctx)]

    events = asyncio.run(run())
    types = [event["type"] for event in events]
    assert types[0] == "start" and types[-1] == "done"
    assert any(event["type"] == "delta" and event["content"] == "你好，这是回答" for event in events)
    system_prompt = fake_ai.calls[0]["messages"][0]["content"]
    assert "默认使用中文" in system_prompt
    assert "论文项目" in system_prompt and "回答务必给出引用" in system_prompt
    assert "用户喜欢简洁的代码示例" in system_prompt

    with session_scope() as db:
        messages = db.query(Message).filter(Message.conversation_id == conversation_id).order_by(Message.created_at).all()
        assert [msg.role for msg in messages] == ["user", "assistant"]
        assert messages[1].content == "你好，这是回答"
        assert messages[1].status == "completed"
        assert messages[1].usage["total_tokens"] == 10.0
        assert db.get(Conversation, conversation_id).title == "请介绍这个项目"


def test_chat_tool_round_executes_calculator_and_returns_tool_message(isolated_settings):
    with session_scope() as db:
        conversation = Conversation(title="新对话", model="fake-model", use_knowledge_base=False)
        db.add(conversation)
        db.flush()
        conversation_id = conversation.id

    tool_call = {
        "id": "call_calc",
        "type": "function",
        "function": {"name": "calculator", "arguments": '{"expression":"6*7"}'},
    }
    fake_ai = ScriptedAI(
        [
            [_round_complete("", tool_calls=[tool_call], finish_reason="tool_calls")],
            [_round_complete("结果是 42")],
        ]
    )
    service = ChatService(isolated_settings, fake_ai, rag=None)

    async def run():
        ctx = await service.prepare_new_message(
            ChatRequest(conversation_id=conversation_id, message="计算 6*7")
        )
        return [event async for event in service.stream_turn(ctx)]

    events = asyncio.run(run())
    status_names = [(event.get("type"), event.get("name"), event.get("status")) for event in events]
    assert ("tool_status", "calculator", "running") in status_names
    assert ("tool_result", "calculator", "done") in status_names
    assert len(fake_ai.calls) == 2
    tool_messages = [m for m in fake_ai.calls[1]["messages"] if m["role"] == "tool"]
    assert tool_messages[-1]["tool_call_id"] == "call_calc"
    assert tool_messages[-1]["content"].strip() == "42"
    final = events[-1]["message"]
    assert final["content"] == "结果是 42"
    assert final["tool_calls"][0]["name"] == "calculator"


def test_regenerate_and_edit_keep_conversation_history_consistent(isolated_settings):
    with session_scope() as db:
        conversation = Conversation(title="新对话", model="fake-model", use_knowledge_base=False, enable_tools=False)
        db.add(conversation)
        db.flush()
        conversation_id = conversation.id

    fake_ai = ScriptedAI(
        [
            [_round_complete("第一次回答")],
            [_round_complete("重新生成的回答")],
            [_round_complete("编辑后的回答")],
        ]
    )
    service = ChatService(isolated_settings, fake_ai, rag=None)

    async def consume(ctx):
        return [event async for event in service.stream_turn(ctx)]

    async def run():
        ctx = await service.prepare_new_message(
            ChatRequest(conversation_id=conversation_id, message="原始问题", enable_tools=False)
        )
        await consume(ctx)
        ctx2 = await service.prepare_regenerate(
            conversation_id, RegenerateRequest(model="fake-model", use_knowledge_base=False)
        )
        await consume(ctx2)
        with session_scope() as db:
            first_user = db.query(Message).filter_by(conversation_id=conversation_id, role="user").one()
            user_id = first_user.id
        ctx3 = await service.prepare_edit_message(
            conversation_id,
            user_id,
            EditMessageRequest(content="改写后的问题", model="fake-model", enable_tools=False),
        )
        await consume(ctx3)

    asyncio.run(run())
    with session_scope() as db:
        rows = db.query(Message).filter_by(conversation_id=conversation_id).order_by(Message.created_at).all()
        assert [(row.role, row.content) for row in rows] == [
            ("user", "改写后的问题"),
            ("assistant", "编辑后的回答"),
        ]
        assert rows[1].status == "completed"


def test_chat_turn_sends_image_attachments_as_multimodal_content(isolated_settings, tmp_path):
    from app.services.chat_attachments import ChatAttachmentStore

    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x00\x03\x00\x01\x00\x05\xfe\xd4\xef\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    store = ChatAttachmentStore(isolated_settings)
    attachment = store.save_image(png, filename="dot.png", content_type="image/png")
    workspace = tmp_path / "vision-workspace"
    workspace.mkdir()
    (workspace / "readme.txt").write_text("workspace file", encoding="utf-8")

    with session_scope() as db:
        project = Project(name="视觉项目", folder_path=str(workspace.resolve()))
        db.add(project)
        db.flush()
        conversation = Conversation(
            title="新对话",
            model="fake-model",
            project_id=project.id,
            use_knowledge_base=False,
            enable_tools=True,
        )
        db.add(conversation)
        db.flush()
        conversation_id = conversation.id

    fake_ai = ScriptedAI([[_round_complete("图中是一个像素点")]])
    service = ChatService(isolated_settings, fake_ai, rag=None)

    async def run():
        ctx = await service.prepare_new_message(
            ChatRequest(
                conversation_id=conversation_id,
                message="这张图是什么？",
                enable_tools=True,
                attachment_ids=[attachment["id"]],
            )
        )
        return [event async for event in service.stream_turn(ctx)]

    events = asyncio.run(run())
    assert events[-1]["message"]["content"] == "图中是一个像素点"
    user_content = fake_ai.calls[0]["messages"][1]["content"]
    assert isinstance(user_content, list)
    assert user_content[0]["type"] == "text"
    assert user_content[1]["type"] == "image_url"
    assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    system_prompt = fake_ai.calls[0]["messages"][0]["content"]
    assert str(workspace.resolve()) in system_prompt
    tool_names = [item["function"]["name"] for item in fake_ai.calls[0]["tools"]]
    assert "read_workspace_file" in tool_names

    with session_scope() as db:
        user = db.query(Message).filter_by(conversation_id=conversation_id, role="user").one()
        assert user.attachments[0]["id"] == attachment["id"]
