"""Document text extraction and overlap-aware chunking."""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup
from docx import Document as DocxDocument
from pypdf import PdfReader

from app.services.errors import ValidationError

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".csv", ".tsv", ".log",
    ".py", ".js", ".jsx", ".ts", ".tsx", ".css", ".sql", ".yaml", ".yml", ".toml", ".ini",
}
HTML_EXTENSIONS = {".html", ".htm", ".xml"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | HTML_EXTENSIONS | {".pdf", ".docx"}


@dataclass
class ParsedPage:
    page_number: int
    text: str


@dataclass
class ChunkDraft:
    chunk_index: int
    text: str
    page_start: int | None
    page_end: int | None
    char_start: int
    char_end: int
    token_estimate: int
    content_hash: str


def _decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _extract_html(data: bytes) -> str:
    soup = BeautifulSoup(data, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return soup.get_text("\n", strip=True)


def extract_pages(data: bytes, filename: str, mime_type: str = "") -> list[ParsedPage]:
    if not data:
        raise ValidationError("文件内容为空")
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf" or mime_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = []
            for index, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                if text:
                    pages.append(ParsedPage(page_number=index, text=text))
            if not pages:
                raise ValidationError("PDF 未提取到可读取的文字内容")
            return pages
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f"PDF 解析失败：{exc}") from exc
    if suffix == ".docx" or mime_type in {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    }:
        try:
            document = DocxDocument(io.BytesIO(data))
            lines = [p.text for p in document.paragraphs if p.text and p.text.strip()]
            for table in document.tables:
                for row in table.rows:
                    cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
                    if cells:
                        lines.append(" | ".join(cells))
            text = "\n".join(lines).strip()
            if not text:
                raise ValidationError("DOCX 未提取到可读取的文字内容")
            return [ParsedPage(page_number=1, text=text)]
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f"DOCX 解析失败：{exc}") from exc
    if suffix in HTML_EXTENSIONS or "html" in mime_type:
        text = _extract_html(data)
    elif suffix in TEXT_EXTENSIONS or mime_type.startswith("text/") or mime_type in {
        "application/json", "application/xml", "application/javascript",
    }:
        text = _decode_bytes(data)
        if suffix == ".json":
            try:
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            except Exception:
                pass
    else:
        raise ValidationError(
            f"暂不支持解析该文件类型：{suffix or mime_type or 'unknown'}。支持 TXT/MD/JSON/CSV/HTML/PDF/DOCX 等文本格式。"
        )
    text = re.sub(r"\r\n?", "\n", text).strip()
    if not text:
        raise ValidationError("文件中没有可提取的文字")
    return [ParsedPage(page_number=1, text=text)]


def _window_text(text: str, size: int, overlap: int) -> list[tuple[str, int, int]]:
    if len(text) <= size:
        return [(text, 0, len(text))]
    pieces: list[tuple[str, int, int]] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(start + size, length)
        if end < length:
            floor = start + max(1, size // 2)
            candidates = []
            for sep in ("\n\n", "\n", "。", ". ", "！", "？", "；", "; "):
                cut = text.rfind(sep, floor, end)
                if cut > start:
                    candidates.append(cut + len(sep))
            if candidates:
                end = min(max(candidates), start + size)
        piece = text[start:end].strip()
        if piece:
            pieces.append((piece, start, end))
        if end >= length:
            break
        next_start = max(end - overlap, start + 1)
        start = next_start
    return pieces


def chunk_pages(
    pages: list[ParsedPage],
    *,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
) -> list[ChunkDraft]:
    if chunk_size < 100:
        chunk_size = 100
    chunk_overlap = max(0, min(chunk_overlap, chunk_size // 2))
    drafts: list[ChunkDraft] = []
    index = 0
    for page in pages:
        normalized = re.sub(r"\r\n?", "\n", page.text).strip()
        if not normalized:
            continue
        for piece, start, end in _window_text(normalized, chunk_size, chunk_overlap):
            drafts.append(
                ChunkDraft(
                    chunk_index=index,
                    text=piece,
                    page_start=page.page_number,
                    page_end=page.page_number,
                    char_start=start,
                    char_end=end,
                    token_estimate=max(1, len(piece) // 4),
                    content_hash=hashlib.sha256(piece.encode("utf-8")).hexdigest(),
                )
            )
            index += 1
    return drafts
