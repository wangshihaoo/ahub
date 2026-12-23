"""Local filesystem helpers for folder-backed workspaces."""

from __future__ import annotations

import os
from pathlib import Path

from app.config import BASE_DIR
from app.services.errors import ValidationError

_SKIP_DIR_NAMES = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
_TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".csv",
    ".tsv",
    ".log",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".htm",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".css",
    ".sql",
    ".sh",
    ".env.example",
}


def normalize_existing_dir(path: str) -> Path:
    raw = Path(str(path or "").strip()).expanduser()
    if not str(raw):
        raise ValidationError("请选择一个本地文件夹")
    if not raw.is_absolute():
        raise ValidationError("文件夹路径必须是绝对路径")
    try:
        resolved = raw.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValidationError("文件夹不存在或已被移动") from exc
    except OSError as exc:
        raise ValidationError(f"无法访问该路径：{exc}") from exc
    if not resolved.is_dir():
        raise ValidationError("所选路径不是文件夹")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise ValidationError("没有权限读取该文件夹")
    return resolved


def list_roots() -> list[dict[str, str]]:
    roots: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(name: str, path: Path) -> None:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            return
        if not resolved.exists() or not resolved.is_dir():
            return
        key = str(resolved)
        if key in seen:
            return
        seen.add(key)
        roots.append({"name": name, "path": key})

    add("主目录", Path.home())
    add("当前应用目录", BASE_DIR)
    mnt = Path("/mnt")
    if mnt.exists():
        for letter in "cdefghijklmnopqrstuvwxyz":
            add(f"Windows {letter.upper()}:", mnt / letter)
    add("根目录", Path("/"))
    return roots


def list_directory(path: str, *, directories_only: bool = True, limit: int = 400) -> dict:
    directory = normalize_existing_dir(path)
    entries: list[dict] = []
    try:
        children = sorted(directory.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    except PermissionError as exc:
        raise ValidationError("没有权限读取该文件夹") from exc
    except OSError as exc:
        raise ValidationError(f"读取文件夹失败：{exc}") from exc

    truncated = False
    for child in children:
        name = child.name
        if name.startswith("."):
            continue
        try:
            is_dir = child.is_dir()
        except OSError:
            continue
        if directories_only and not is_dir:
            continue
        try:
            resolved = str(child.resolve())
        except OSError:
            resolved = str(child)
        entries.append({"name": name, "path": resolved, "is_dir": is_dir})
        if len(entries) >= limit:
            truncated = True
            break

    parent = None if directory.parent == directory else str(directory.parent)
    return {
        "path": str(directory),
        "name": directory.name or str(directory),
        "parent": parent,
        "entries": entries,
        "truncated": truncated,
    }


def resolve_inside_workspace(root: str | Path, relative: str = ".") -> Path:
    workspace = normalize_existing_dir(str(root))
    candidate = (relative or ".").replace("\\", "/").strip() or "."
    if candidate.startswith("/"):
        target = Path(candidate).expanduser()
    else:
        target = workspace / candidate
    try:
        resolved = target.resolve(strict=False)
    except OSError as exc:
        raise ValidationError(f"无法解析路径：{exc}") from exc
    try:
        resolved.relative_to(workspace)
    except ValueError as exc:
        raise ValidationError("只能访问当前项目文件夹内的路径") from exc
    return resolved


def list_workspace_entries(root: str | Path, relative: str = ".", *, limit: int = 200) -> dict:
    target = resolve_inside_workspace(root, relative)
    if not target.exists():
        raise ValidationError("路径不存在")
    if target.is_file():
        return {
            "path": str(target),
            "is_dir": False,
            "entries": [{"name": target.name, "path": str(target), "is_dir": False, "size_bytes": target.stat().st_size}],
        }
    if not target.is_dir():
        raise ValidationError("路径不是文件或文件夹")
    entries: list[dict] = []
    truncated = False
    try:
        children = sorted(target.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    except OSError as exc:
        raise ValidationError(f"读取项目文件夹失败：{exc}") from exc
    for child in children:
        if child.name.startswith(".") or child.name in _SKIP_DIR_NAMES:
            continue
        try:
            is_dir = child.is_dir()
            size = 0 if is_dir else int(child.stat().st_size)
        except OSError:
            continue
        entries.append({"name": child.name, "relative_path": str(child.relative_to(normalize_existing_dir(str(root)))), "is_dir": is_dir, "size_bytes": size})
        if len(entries) >= limit:
            truncated = True
            break
    workspace = normalize_existing_dir(str(root))
    return {
        "workspace": str(workspace),
        "path": str(target),
        "relative_path": str(target.relative_to(workspace)) if target != workspace else ".",
        "is_dir": True,
        "entries": entries,
        "truncated": truncated,
    }


def read_workspace_file(root: str | Path, relative: str, *, max_chars: int = 12000) -> dict:
    target = resolve_inside_workspace(root, relative)
    if not target.exists() or not target.is_file():
        raise ValidationError("文件不存在")
    suffix = target.suffix.lower()
    if suffix not in _TEXT_SUFFIXES and suffix:
        # Allow extensionless text-like files after a decode attempt.
        pass
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise ValidationError(f"无法读取文件：{exc}") from exc
    if size > 2_000_000:
        raise ValidationError("文件过大，请缩小范围后再读取")
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError("该文件不是可读取的文本文件") from exc
    except OSError as exc:
        raise ValidationError(f"读取文件失败：{exc}") from exc
    truncated = len(text) > max_chars
    workspace = normalize_existing_dir(str(root))
    return {
        "path": str(target),
        "relative_path": str(target.relative_to(workspace)),
        "size_bytes": size,
        "truncated": truncated,
        "content": text[:max_chars],
    }


def search_workspace_files(root: str | Path, query: str, *, limit: int = 30) -> dict:
    workspace = normalize_existing_dir(str(root))
    needle = (query or "").strip().lower()
    if not needle:
        raise ValidationError("搜索关键词不能为空")
    hits: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [name for name in dirnames if not name.startswith(".") and name not in _SKIP_DIR_NAMES]
        for filename in filenames:
            if filename.startswith("."):
                continue
            if needle not in filename.lower():
                continue
            path = Path(dirpath) / filename
            try:
                relative = str(path.relative_to(workspace))
                size = int(path.stat().st_size)
            except OSError:
                continue
            hits.append({"name": filename, "relative_path": relative, "size_bytes": size})
            if len(hits) >= limit:
                return {"query": query, "hits": hits, "truncated": True}
    return {"query": query, "hits": hits, "truncated": False}
