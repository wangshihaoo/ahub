"""Neo4j graph store for entities, relations and entity-to-chunk provenance."""

from __future__ import annotations

import logging
from typing import Any

from neo4j import GraphDatabase

from app.config import Settings
from app.services.errors import UpstreamServiceError

logger = logging.getLogger(__name__)


class GraphStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._driver = None

    def _driver_or_raise(self):
        if self._driver is None:
            try:
                self._driver = GraphDatabase.driver(
                    self.settings.neo4j_uri.strip(),
                    auth=(self.settings.neo4j_username, self.settings.neo4j_password),
                    connection_timeout=5.0,
                    connection_acquisition_timeout=10.0,
                )
            except Exception as exc:
                raise UpstreamServiceError(
                    f"连接 Neo4j 失败：{type(exc).__name__}: {str(exc)[:400]}",
                    status_code=502,
                    code="neo4j_error",
                ) from exc
        return self._driver

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.close()
            finally:
                self._driver = None

    def ensure_constraints(self) -> None:
        driver = self._driver_or_raise()
        statements = [
            "CREATE CONSTRAINT ahub_entity_id IF NOT EXISTS FOR (e:Entity) REQUIRE e.id IS UNIQUE",
            "CREATE CONSTRAINT ahub_chunk_id IF NOT EXISTS FOR (c:Chunk) REQUIRE c.chunk_id IS UNIQUE",
            "CREATE INDEX ahub_entity_name IF NOT EXISTS FOR (e:Entity) ON (e.name)",
        ]
        try:
            with driver.session(database=self.settings.neo4j_database) as session:
                for statement in statements:
                    session.run(statement)
        except Exception as exc:
            logger.warning("Neo4j constraint initialization warning: %s", exc)

    def replace_document_graph(
        self,
        *,
        document_id: str,
        knowledge_base_id: str,
        filename: str,
        chunks: list[dict[str, Any]],
        entities: list[dict[str, Any]],
        relations: list[dict[str, Any]],
    ) -> None:
        driver = self._driver_or_raise()
        try:
            with driver.session(database=self.settings.neo4j_database) as session:
                session.run(
                    "MATCH (c:Chunk {document_id: $document_id}) DETACH DELETE c",
                    document_id=document_id,
                )
                session.run(
                    "MATCH ()-[r:RELATED {document_id: $document_id}]->() DELETE r",
                    document_id=document_id,
                )
                session.run(
                    """
                    UNWIND $chunks AS chunk
                    MERGE (c:Chunk {chunk_id: chunk.chunk_id})
                    SET c.document_id = $document_id,
                        c.knowledge_base_id = $knowledge_base_id,
                        c.filename = $filename,
                        c.chunk_index = chunk.chunk_index,
                        c.page_start = chunk.page_start,
                        c.page_end = chunk.page_end,
                        c.preview = chunk.preview
                    """,
                    chunks=chunks,
                    document_id=document_id,
                    knowledge_base_id=knowledge_base_id,
                    filename=filename,
                )
                if entities:
                    session.run(
                        """
                        UNWIND $entities AS entity
                        MERGE (e:Entity {id: entity.id})
                        SET e.name = entity.name,
                            e.normalized_name = entity.normalized_name,
                            e.type = entity.type,
                            e.description = coalesce(entity.description, ''),
                            e.knowledge_base_id = $knowledge_base_id
                        WITH e, entity
                        MATCH (c:Chunk {chunk_id: entity.chunk_id})
                        MERGE (e)-[m:MENTIONED_IN]->(c)
                        SET m.confidence = coalesce(entity.confidence, 1.0)
                        """,
                        entities=entities,
                        knowledge_base_id=knowledge_base_id,
                    )
                if relations:
                    session.run(
                        """
                        UNWIND $relations AS rel
                        MATCH (source:Entity {id: rel.source_id})
                        MATCH (target:Entity {id: rel.target_id})
                        MATCH (c:Chunk {chunk_id: rel.chunk_id})
                        MERGE (source)-[r:RELATED {
                            type: rel.type,
                            chunk_id: rel.chunk_id,
                            document_id: $document_id
                        }]->(target)
                        SET r.description = coalesce(rel.description, ''),
                            r.confidence = coalesce(rel.confidence, 1.0)
                        """,
                        relations=relations,
                        document_id=document_id,
                    )
        except Exception as exc:
            raise UpstreamServiceError(
                f"写入 Neo4j 失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="neo4j_error",
            ) from exc

    def delete_document_graph(self, document_id: str) -> None:
        driver = self._driver_or_raise()
        try:
            with driver.session(database=self.settings.neo4j_database) as session:
                session.run(
                    "MATCH (c:Chunk {document_id: $document_id}) DETACH DELETE c",
                    document_id=document_id,
                )
                session.run(
                    "MATCH ()-[r:RELATED {document_id: $document_id}]->() DELETE r",
                    document_id=document_id,
                )
                session.run("MATCH (e:Entity) WHERE NOT (e)-[:MENTIONED_IN]->() DELETE e")
        except Exception as exc:
            raise UpstreamServiceError(
                f"删除 Neo4j 图数据失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="neo4j_error",
            ) from exc

    def stats(self, knowledge_base_id: str = "default") -> dict[str, int]:
        driver = self._driver_or_raise()
        try:
            with driver.session(database=self.settings.neo4j_database) as session:
                entity_count = session.run(
                    "MATCH (e:Entity {knowledge_base_id: $kb}) RETURN count(e) AS c",
                    kb=knowledge_base_id,
                ).single()["c"]
                relation_count = session.run(
                    """
                    MATCH (:Entity {knowledge_base_id: $kb})-[r:RELATED]->(:Entity)
                    RETURN count(r) AS c
                    """,
                    kb=knowledge_base_id,
                ).single()["c"]
                chunk_count = session.run(
                    "MATCH (c:Chunk {knowledge_base_id: $kb}) RETURN count(c) AS c",
                    kb=knowledge_base_id,
                ).single()["c"]
            return {
                "entities": int(entity_count or 0),
                "relations": int(relation_count or 0),
                "chunks": int(chunk_count or 0),
            }
        except Exception as exc:
            raise UpstreamServiceError(
                f"读取 Neo4j 统计失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="neo4j_error",
            ) from exc

    def search_entities(
        self, query: str, limit: int = 20, knowledge_base_id: str = "default"
    ) -> list[dict[str, Any]]:
        driver = self._driver_or_raise()
        try:
            with driver.session(database=self.settings.neo4j_database) as session:
                rows = session.run(
                    """
                    MATCH (e:Entity)
                    WHERE toLower(e.name) CONTAINS toLower($search_term)
                      AND e.knowledge_base_id = $knowledge_base_id
                    RETURN e.id AS id, e.name AS name, e.type AS type,
                           e.description AS description
                    LIMIT $limit
                    """,
                    search_term=query,
                    limit=limit,
                    knowledge_base_id=knowledge_base_id,
                )
                return [dict(row) for row in rows]
        except Exception as exc:
            raise UpstreamServiceError(
                f"查询 Neo4j 实体失败：{type(exc).__name__}: {str(exc)[:400]}",
                status_code=502,
                code="neo4j_error",
            ) from exc

    def health(self) -> tuple[bool, str]:
        try:
            self._driver_or_raise().verify_connectivity()
            return True, "ok"
        except Exception as exc:  # pragma: no cover - live service
            return False, f"{type(exc).__name__}: {exc}"
