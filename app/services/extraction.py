"""LLM-based entity/relation extraction for the Neo4j knowledge graph."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from app.services.bailian import BailianSyncClient
from app.services.errors import AppServiceError

logger = logging.getLogger(__name__)

EXTRACTION_SYSTEM_PROMPT = """你是知识图谱抽取器。请从给定文本切片中抽取实体和实体间关系。
只输出一个 JSON 对象，不要输出 Markdown 或解释。格式：
{
  "entities": [
    {"name": "实体名", "type": "人物|组织|地点|产品|概念|事件|其他", "description": "简短描述"}
  ],
  "relations": [
    {"source": "主体实体名", "target": "客体实体名", "type": "关系类型（大写下划线，如WORKS_AT）", "description": "关系描述"}
  ]
}
要求：
1. 实体名使用原文中出现的名称，关系只使用本次 entities 中列出的实体名。
2. 忽略代词和无意义泛称。
3. 没有可抽取内容时返回 {"entities": [], "relations": []}。
"""


def normalize_entity_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def canonical_entity_id(knowledge_base_id: str, name: str, entity_type: str) -> str:
    raw = f"{knowledge_base_id}:{normalize_entity_name(name)}:{entity_type.strip().lower()}"
    return "ent_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def extract_graph_from_chunks(
    bailian: BailianSyncClient,
    *,
    knowledge_base_id: str,
    chunks: list[dict[str, Any]],
    max_chunks: int = 20,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return deduplicated entity mentions and relations with chunk provenance."""

    entities_out: list[dict[str, Any]] = []
    relations_out: list[dict[str, Any]] = []
    seen_mentions: set[tuple[str, str]] = set()
    seen_relations: set[tuple[str, str, str, str]] = set()
    for chunk in chunks[:max_chunks]:
        chunk_id = chunk["chunk_id"]
        text = chunk["content"]
        try:
            result = bailian.chat_json(
                [
                    {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": f"文档：《{chunk.get('filename', '')}》\n切片：\n{text[:6000]}"},
                ]
            )
        except AppServiceError as exc:
            logger.warning("Graph extraction skipped for chunk %s: %s", chunk_id, exc)
            continue
        except Exception as exc:  # external boundary
            logger.warning("Graph extraction failed for chunk %s: %s", chunk_id, exc)
            continue
        name_to_entity: dict[str, dict[str, Any]] = {}
        raw_entities = result.get("entities") or []
        if isinstance(raw_entities, dict):
            raw_entities = [raw_entities]
        for raw in raw_entities:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            if not name or len(name) > 200:
                continue
            entity_type = str(raw.get("type") or "其他").strip()[:60] or "其他"
            entity_id = canonical_entity_id(knowledge_base_id, name, entity_type)
            record = {
                "id": entity_id,
                "name": name,
                "normalized_name": normalize_entity_name(name),
                "type": entity_type,
                "description": str(raw.get("description") or "")[:1000],
                "chunk_id": chunk_id,
                "confidence": 1.0,
            }
            name_to_entity[name] = record
            name_to_entity[normalize_entity_name(name)] = record
            key = (entity_id, chunk_id)
            if key not in seen_mentions:
                seen_mentions.add(key)
                entities_out.append(record)
        raw_relations = result.get("relations") or []
        if isinstance(raw_relations, dict):
            raw_relations = [raw_relations]
        for raw in raw_relations:
            if not isinstance(raw, dict):
                continue
            source_name = str(raw.get("source") or "").strip()
            target_name = str(raw.get("target") or "").strip()
            source = name_to_entity.get(source_name) or name_to_entity.get(normalize_entity_name(source_name))
            target = name_to_entity.get(target_name) or name_to_entity.get(normalize_entity_name(target_name))
            if not source or not target or source["id"] == target["id"]:
                continue
            rel_type = re.sub(r"[^A-Za-z0-9_]+", "_", str(raw.get("type") or "RELATED_TO").upper()).strip("_") or "RELATED_TO"
            rel_type = rel_type[:80]
            key = (source["id"], target["id"], rel_type, chunk_id)
            if key in seen_relations:
                continue
            seen_relations.add(key)
            relations_out.append(
                {
                    "source_id": source["id"],
                    "target_id": target["id"],
                    "type": rel_type,
                    "description": str(raw.get("description") or "")[:1000],
                    "chunk_id": chunk_id,
                    "confidence": 1.0,
                }
            )
    return entities_out, relations_out
