"""SQLAlchemy engine/session management for PostgreSQL (SQLite in unit tests)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def _ensure_compat_columns(engine: Engine) -> None:
    """Lightweight additive migration for databases created by older builds.

    The project uses ``create_all`` rather than shipping destructive resets. New
    tables are created automatically; this helper only adds the nullable
    ``conversations.project_id`` column and its index when upgrading an existing
    database file/volume in place.
    """

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        if "conversations" in tables:
            columns = {column["name"] for column in inspector.get_columns("conversations")}
            if "project_id" not in columns:
                conn.execute(text("ALTER TABLE conversations ADD COLUMN project_id VARCHAR(64)"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_conversations_project_id ON conversations (project_id)")
            )
        if "projects" in tables:
            project_columns = {column["name"] for column in inspector.get_columns("projects")}
            if "folder_path" not in project_columns:
                conn.execute(text("ALTER TABLE projects ADD COLUMN folder_path VARCHAR(2048)"))
            conn.execute(
                text("CREATE UNIQUE INDEX IF NOT EXISTS uq_projects_folder_path ON projects (folder_path)")
            )
        if "messages" in tables:
            message_columns = {column["name"] for column in inspector.get_columns("messages")}
            if "attachments" not in message_columns:
                conn.execute(text("ALTER TABLE messages ADD COLUMN attachments JSON"))
            conn.execute(text("UPDATE messages SET attachments = '[]' WHERE attachments IS NULL"))


def configure_database(url: str | None = None, *, echo: bool = False) -> Engine:
    global _engine, _session_factory
    settings = get_settings()
    db_url = url or settings.postgresql
    kwargs: dict = {"echo": echo, "future": True}
    if db_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = settings.db_pool_size
        kwargs["max_overflow"] = settings.db_max_overflow
    engine = create_engine(db_url, **kwargs)
    if db_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _sqlite_fk_pragma(dbapi_connection, _connection_record):  # pragma: no cover - tiny adapter
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    _engine = engine
    _session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return engine


def get_engine() -> Engine:
    if _engine is None:
        configure_database()
    assert _engine is not None
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    if _session_factory is None:
        configure_database()
    assert _session_factory is not None
    return _session_factory


def init_db(url: str | None = None) -> None:
    # Import models lazily so all tables are registered on Base.metadata.
    import app.models  # noqa: F401

    engine = configure_database(url) if (url is not None or _engine is None) else _engine
    assert engine is not None
    Base.metadata.create_all(bind=engine)
    _ensure_compat_columns(engine)


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def database_health() -> tuple[bool, str]:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:  # pragma: no cover - depends on live infrastructure
        return False, f"{type(exc).__name__}: {exc}"
