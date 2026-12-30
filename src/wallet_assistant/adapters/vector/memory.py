from __future__ import annotations

import math

from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings


def _cosine(a: list[float], b: list[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a) * sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


class MemoryVectorStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._chunks: dict[str, Chunk] = {}

    async def start(self, dimensions: int) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...

    async def upsert(self, chunks: list[Chunk]) -> None:
        self._chunks |= {c.id: c for c in chunks}

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        hits = [
            SearchHit(c.document_id, c.text, c.source, _cosine(vector, c.vector))
            for c in self._chunks.values()
            if c.knowledge_base_id in knowledge_base_ids and (documents is None or c.document_id in documents)
        ]
        return sorted(hits, key=lambda h: -h.score)[:limit]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        self._chunks = {
            k: c
            for k, c in self._chunks.items()
            if c.knowledge_base_id != knowledge_base_id or (document_id and c.document_id != document_id)
        }
