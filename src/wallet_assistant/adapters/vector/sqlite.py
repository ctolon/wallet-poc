"""Passages in a SQLite file with sqlite-vec. There is no index: every search compares the question with all passages of the
knowledge base, in C, which is quick enough for some hundred thousand of them."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import quote

import sqlite_vec

from wallet_assistant.adapters.sqlite_file import SqliteFile
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
  id TEXT PRIMARY KEY, knowledge_base_id TEXT NOT NULL, document_id TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL, vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_place ON chunks (knowledge_base_id, document_id)
"""


def _load(db: sqlite3.Connection) -> None:
    if not hasattr(db, "enable_load_extension"):
        raise RuntimeError(
            "this Python was built without extensions for SQLite, which sqlite-vec needs; the one that uv installs has them"
        )
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)


class SqliteVectorStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._name = settings.collection
        self._file = SqliteFile(
            Path(settings.path) / f"{quote(settings.collection, safe='')}.db", SCHEMA, _load
        )

    async def start(self, dimensions: int) -> None:
        await self._file.start()
        found = await self._file.read("SELECT vec_length(vector) FROM chunks LIMIT 1")
        if found and found[0][0] != dimensions:
            await self._file.close()
            raise RuntimeError(
                f"collection {self._name} holds vectors with {found[0][0]} dimensions and the embedding model gives {dimensions}; name a new vector.collection"
            )

    async def ping(self) -> None:
        await self._file.ping()

    async def close(self) -> None:
        await self._file.close()

    async def upsert(self, chunks: list[Chunk]) -> None:
        def write(db: sqlite3.Connection) -> None:
            rows = (
                (
                    c.id,
                    c.knowledge_base_id,
                    c.document_id,
                    c.text,
                    c.source,
                    sqlite_vec.serialize_float32(c.vector),
                )
                for c in chunks
            )
            db.executemany("INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?, ?)", rows)

        await self._file.write(write)

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        only = None if documents is None else json.dumps(documents)
        rows = await self._file.read(
            """SELECT document_id, text, source, coalesce(1 - vec_distance_cosine(vector, ?), 0) AS score FROM chunks
            WHERE knowledge_base_id IN (SELECT value FROM json_each(?)) AND (? IS NULL OR document_id IN (SELECT value FROM json_each(?)))
            ORDER BY score DESC LIMIT ?""",
            sqlite_vec.serialize_float32(vector), json.dumps(knowledge_base_ids), only, only, limit,
        )  # fmt: skip
        return [SearchHit(*row) for row in rows]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        query = "DELETE FROM chunks WHERE knowledge_base_id = ? AND document_id = coalesce(?, document_id)"
        await self._file.write(lambda db: db.execute(query, (knowledge_base_id, document_id)))
