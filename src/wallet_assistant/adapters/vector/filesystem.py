"""Passages in a folder, for one machine and small collections: every search compares the question with all of them."""

from __future__ import annotations

import asyncio
import json
import math
import shutil
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

from wallet_assistant.adapters.files import write_file
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

Loaded = list[tuple[Chunk, float]]


def _name(text: str) -> str:
    return "=" + quote(text, safe="")


class FilesystemVectorStore:
    """`<collection>/<knowledge base>/<document>/<first passage>.json`. Processes that share the folder see each other's changes."""

    def __init__(self, settings: VectorSettings) -> None:
        self._root = Path(settings.path) / _name(settings.collection)
        self._loaded: dict[Path, tuple[int, Loaded]] = {}

    async def start(self, dimensions: int) -> None:
        await asyncio.to_thread(self._root.mkdir, parents=True, exist_ok=True)

    async def ping(self) -> None:
        if not await asyncio.to_thread(self._root.is_dir):
            raise FileNotFoundError(self._root)

    async def close(self) -> None: ...

    async def upsert(self, chunks: list[Chunk]) -> None:
        """Passages of one document come in batches, and a document that is read again is deleted before."""
        batches: dict[Path, list[Chunk]] = {}
        for c in chunks:
            batches.setdefault(self._root / _name(c.knowledge_base_id) / _name(c.document_id), []).append(c)

        def write() -> None:
            for folder, batch in batches.items():
                data = json.dumps([asdict(c) for c in batch], ensure_ascii=False).encode()
                write_file(folder / f"{_name(batch[0].id)}.json", data)

        await asyncio.to_thread(write)

    def _read(self, file: Path) -> Loaded:
        try:
            changed = file.stat().st_mtime_ns
            if file not in self._loaded or self._loaded[file][0] != changed:
                found = [Chunk(**c) for c in json.loads(file.read_bytes())]
                self._loaded[file] = (
                    changed,
                    [(c, math.sqrt(math.sumprod(c.vector, c.vector))) for c in found],
                )
            return self._loaded[file][1]
        except FileNotFoundError:  # deleted in between
            return []

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        def look() -> list[SearchHit]:
            length, only = (
                math.sqrt(math.sumprod(vector, vector)),
                None if documents is None else set(documents),
            )
            files = [
                f
                for kb in knowledge_base_ids
                for f in (self._root / _name(kb)).glob("*/*.json")
                if f.name[0] != "."
            ]
            asked, there = {_name(kb) for kb in knowledge_base_ids}, set(files)
            for gone in [f for f in list(self._loaded) if f.parent.parent.name in asked and f not in there]:
                self._loaded.pop(gone, None)
            hits = [
                SearchHit(
                    c.document_id,
                    c.text,
                    c.source,
                    math.sumprod(vector, c.vector) / (length * own) if length and own else 0.0,
                )
                for f in files
                for c, own in self._read(f)
                if only is None or c.document_id in only
            ]
            return sorted(hits, key=lambda h: -h.score)[:limit]

        return await asyncio.to_thread(look)

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        folder = self._root / _name(knowledge_base_id)
        await asyncio.to_thread(shutil.rmtree, folder / _name(document_id) if document_id else folder, True)
