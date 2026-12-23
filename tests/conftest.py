from __future__ import annotations

import pytest

from app import database
from app.config import get_settings
from app.deps import clear_dependency_caches


@pytest.fixture(autouse=True)
def isolated_settings(request, tmp_path, monkeypatch):
    if request.node.get_closest_marker("infra"):
        # Integration tests intentionally use the real services configured in .env.
        yield get_settings()
        return

    db_path = tmp_path / "ahub-test.sqlite3"
    monkeypatch.setenv("postgresql", f"sqlite:///{db_path}")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    monkeypatch.setenv("ENABLE_LOCAL_KB_DEFAULT", "true")
    monkeypatch.setenv("INIT_EXTERNAL_SERVICES_ON_STARTUP", "false")
    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "false")
    monkeypatch.setenv("CHAT_ATTACHMENTS_DIR", str(tmp_path / "chat-attachments"))
    get_settings.cache_clear()
    clear_dependency_caches()
    database.init_db()
    settings = get_settings()
    yield settings
    if database._engine is not None:
        database._engine.dispose()
    database._engine = None
    database._session_factory = None
    get_settings.cache_clear()
    clear_dependency_caches()
