"""The text of passages, encrypted before it reaches the vector store."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.application.ports import Chunk, SearchHit, VectorStore

_SEALED = re.compile(r"e:[0-9a-f]{8}:")


class EncryptedVectors:
    """Reads both, so it can be switched on and off: each document changes when it is indexed again."""

    def __init__(self, inner: VectorStore, cipher: Cipher, seal: bool) -> None:
        self._inner, self._cipher, self._seal = inner, cipher, seal

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _open(self, text: str) -> str:
        return self._cipher.decrypt(text) if _SEALED.match(text) else text

    async def start(self, dimensions: int) -> None:
        await self._inner.start(dimensions)

    async def upsert(self, chunks: list[Chunk]) -> None:
        if self._seal and self._cipher.name:
            chunks = [
                replace(c, text=self._cipher.encrypt(c.text), source=self._cipher.encrypt(c.source))
                for c in chunks
            ]
        await self._inner.upsert(chunks)

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        found = await self._inner.search(knowledge_base_ids, vector, limit, documents)
        return [replace(h, text=self._open(h.text), source=self._open(h.source)) for h in found]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        await self._inner.delete(knowledge_base_id, document_id)

    async def ping(self) -> None:
        await self._inner.ping()

    async def close(self) -> None:
        await self._inner.close()
