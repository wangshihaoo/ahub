from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import session_scope
from app.main import app
from app.models import Conversation, Message, utcnow


def make_client():
    return TestClient(app)


def test_config_static_frontend_and_missing_openai_key():
    with make_client() as client:
        config = client.get("/api/config")
        assert config.status_code == 200
        payload = config.json()
        assert payload["default_use_knowledge_base"] is True
        assert payload["openai_configured"] is False
        assert payload["bailian_configured"] is False
        assert payload["kb_llm_model"] == "qwen-plus"
        assert payload["embedding_model"] == "text-embedding-v4"
        assert payload["rerank_model"] == "gte-rerank-v2"

        models = client.get("/api/models")
        assert models.status_code == 503
        assert models.json()["code"] == "not_configured"

        index = client.get("/")
        assert index.status_code == 200
        assert "/static/app.js" in index.text
        assert "settings-global-instructions" in index.text
        assert "memory-form" in index.text
        script = client.get("/static/app.js")
        assert script.status_code == 200
        assert "consumeSSE" in script.text


def test_projects_conversation_filter_export_and_delete_project():
    with make_client() as client:
        created = client.post(
            "/api/projects",
            json={"name": "研究项目", "description": "本地研究", "instructions": "回答附带来源"},
        )
        assert created.status_code == 201
        project = created.json()
        project_id = project["id"]
        assert project["conversation_count"] == 0

        conversation = client.post(
            "/api/conversations",
            json={"title": "项目对话", "project_id": project_id, "use_knowledge_base": None},
        )
        assert conversation.status_code == 200
        conversation_data = conversation.json()
        conversation_id = conversation_data["id"]
        assert conversation_data["project_id"] == project_id
        assert conversation_data["use_knowledge_base"] is True

        filtered = client.get("/api/conversations", params={"project_id": project_id})
        assert filtered.status_code == 200
        assert [row["id"] for row in filtered.json()] == [conversation_id]

        listing = client.get("/api/projects").json()
        assert listing[0]["conversation_count"] == 1

        updated = client.patch(
            f"/api/conversations/{conversation_id}",
            json={"title": "改名后的对话", "temperature": 0.3},
        )
        assert updated.status_code == 200
        assert updated.json()["title"] == "改名后的对话"
        assert updated.json()["temperature"] == 0.3

        with session_scope() as db:
            user = Message(
                conversation_id=conversation_id,
                role="user",
                content="请总结这份资料",
                status="completed",
                created_at=utcnow(),
            )
            assistant = Message(
                conversation_id=conversation_id,
                role="assistant",
                content="# 总结\n\n这是结论 [1]。",
                status="completed",
                citations=[{"index": 1, "filename": "report.pdf", "score": 0.91}],
                created_at=utcnow(),
            )
            db.add_all([user, assistant])

        exported_md = client.get(f"/api/conversations/{conversation_id}/export", params={"format": "markdown"})
        assert exported_md.status_code == 200
        assert "attachment" in exported_md.headers["content-disposition"]
        assert "## 用户" in exported_md.text
        assert "report.pdf" in exported_md.text
        exported_json = client.get(f"/api/conversations/{conversation_id}/export", params={"format": "json"})
        assert exported_json.status_code == 200
        assert exported_json.json()["messages"][0]["content"] == "请总结这份资料"

        deleted = client.delete(f"/api/projects/{project_id}")
        assert deleted.status_code == 200
        with session_scope() as db:
            assert db.get(Conversation, conversation_id).project_id is None
        assert client.get("/api/projects").json() == []

        removed = client.delete(f"/api/conversations/{conversation_id}")
        assert removed.status_code == 200
        assert client.get(f"/api/conversations/{conversation_id}").status_code == 404

        missing = client.post("/api/projects", json={"name": "   "})
        assert missing.status_code == 422


def test_preferences_and_memories_crud_with_error_cases():
    with make_client() as client:
        prefs = client.get("/api/workspace/preferences")
        assert prefs.status_code == 200
        assert prefs.json()["memory_enabled"] is True

        patched = client.patch(
            "/api/workspace/preferences",
            json={
                "nickname": "王同学",
                "occupation": "后端工程师",
                "custom_instructions": "回答时默认先给结论",
                "response_style": "concise",
                "memory_enabled": True,
            },
        )
        assert patched.status_code == 200
        assert patched.json()["response_style"] == "concise"
        assert patched.json()["custom_instructions"] == "回答时默认先给结论"

        first = client.post(
            "/api/memories",
            json={"content": "我偏好 Python 3.10", "category": "preference"},
        )
        assert first.status_code == 201
        memory_id = first.json()["id"]
        duplicate = client.post("/api/memories", json={"content": "我偏好 python 3.10"})
        assert duplicate.status_code == 201
        assert duplicate.json()["id"] == memory_id

        listed = client.get("/api/memories")
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        updated = client.patch(f"/api/memories/{memory_id}", json={"content": "我偏好 Python 3.10 与 FastAPI"})
        assert updated.status_code == 200
        assert updated.json()["content"] == "我偏好 Python 3.10 与 FastAPI"

        deleted = client.delete(f"/api/memories/{memory_id}")
        assert deleted.status_code == 204
        assert client.get("/api/memories").json() == []
        assert client.delete(f"/api/memories/{memory_id}").status_code == 404
        assert client.post("/api/memories", json={"content": "   "}).status_code == 422
        assert client.post("/api/memories", json={"content": "x", "source_conversation_id": "missing"}).status_code == 404
