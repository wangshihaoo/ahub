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
        assert "archived-list" in index.text
        assert "prompt-settings-btn" in index.text
        assert "open-app-settings-btn" in index.text
        script = client.get("/static/app.js")
        assert script.status_code == 200
        assert "consumeSSE" in script.text


def test_projects_conversation_filter_export_and_delete_project(tmp_path):
    folder = tmp_path / "research-workspace"
    folder.mkdir()
    with make_client() as client:
        missing_folder = client.post("/api/projects", json={"name": "无文件夹项目"})
        assert missing_folder.status_code == 422

        created = client.post(
            "/api/projects",
            json={
                "name": "研究项目",
                "description": "本地研究",
                "instructions": "回答附带来源",
                "folder_path": str(folder),
            },
        )
        assert created.status_code == 201
        project = created.json()
        project_id = project["id"]
        assert project["conversation_count"] == 0
        assert project["folder_path"] == str(folder.resolve())

        reused = client.post("/api/projects", json={"folder_path": str(folder)})
        assert reused.status_code == 201
        assert reused.json()["id"] == project_id

        listed_roots = client.get("/api/fs/roots")
        assert listed_roots.status_code == 200
        assert listed_roots.json()["roots"]
        listed_dir = client.get("/api/fs/list", params={"path": str(tmp_path)})
        assert listed_dir.status_code == 200
        assert any(entry["name"] == "research-workspace" for entry in listed_dir.json()["entries"])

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

        unnamed = client.post("/api/projects", json={"name": "   ", "folder_path": str(folder)})
        assert unnamed.status_code == 201
        assert unnamed.json()["name"] == "research-workspace"

        no_project = client.post("/api/conversations", json={"title": "未选项目"})
        assert no_project.status_code == 400

        missing_dir = client.post("/api/projects", json={"folder_path": str(tmp_path / "does-not-exist")})
        assert missing_dir.status_code == 400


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


def test_archive_restore_and_chat_image_upload(tmp_path):
    folder = tmp_path / "archive-workspace"
    folder.mkdir()
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x00\x03\x00\x01\x00\x05\xfe\xd4\xef\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    with make_client() as client:
        project = client.post("/api/projects", json={"folder_path": str(folder)}).json()
        conversation = client.post(
            "/api/conversations",
            json={"title": "待归档", "project_id": project["id"]},
        ).json()
        conversation_id = conversation["id"]

        archived = client.patch(f"/api/conversations/{conversation_id}", json={"archived": True})
        assert archived.status_code == 200
        assert archived.json()["archived"] is True
        active = client.get("/api/conversations", params={"project_id": project["id"]})
        assert active.json() == []
        archived_list = client.get("/api/conversations", params={"archived": True})
        assert [row["id"] for row in archived_list.json()] == [conversation_id]

        restored = client.patch(f"/api/conversations/{conversation_id}", json={"archived": False})
        assert restored.status_code == 200
        assert restored.json()["archived"] is False
        assert [row["id"] for row in client.get("/api/conversations", params={"project_id": project["id"]}).json()] == [
            conversation_id
        ]

        uploaded = client.post(
            "/api/chat/attachments",
            files={"file": ("dot.png", png, "image/png")},
        )
        assert uploaded.status_code == 200
        payload = uploaded.json()
        assert payload["kind"] == "image"
        downloaded = client.get(payload["url"])
        assert downloaded.status_code == 200
        assert downloaded.content.startswith(b"\x89PNG")

        rejected = client.post(
            "/api/chat/attachments",
            files={"file": ("note.txt", b"hello", "text/plain")},
        )
        assert rejected.status_code == 400
