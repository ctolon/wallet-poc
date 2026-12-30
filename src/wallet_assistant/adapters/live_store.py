"""Where changes made while the application runs are kept: every change is a new version of a named document."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from wallet_assistant.adapters.files import write_file
from wallet_assistant.application.ports import LiveStore, UowFactory
from wallet_assistant.config.settings import LiveConfigSettings
from wallet_assistant.domain.errors import Conflict
from wallet_assistant.domain.models import LiveVersion


class MemoryLiveStore:
    """For one process, until it ends."""

    def __init__(self) -> None:
        self._all: dict[str, list[LiveVersion]] = {}

    async def newest(self) -> dict[str, int]:
        return {name: entries[-1].version for name, entries in self._all.items()}

    async def read(self, name: str, version: int | None = None) -> LiveVersion | None:
        found = [e for e in self._all.get(name, []) if version in (None, e.version)]
        return found[-1] if found else None

    async def history(self, name: str, limit: int) -> list[LiveVersion]:
        return self._all.get(name, [])[::-1][:limit]

    async def add(self, entry: LiveVersion) -> None:
        entries = self._all.setdefault(entry.name, [])
        if entries and entries[-1].version >= entry.version:
            raise Conflict("somebody else made a change at the same time")
        entries.append(entry)


class DatabaseLiveStore:
    """The table `live_config`; the content is encrypted."""

    def __init__(self, uow: UowFactory) -> None:
        self._uow = uow

    async def newest(self) -> dict[str, int]:
        async with self._uow() as uow:
            return await uow.newest_live()

    async def read(self, name: str, version: int | None = None) -> LiveVersion | None:
        which: dict[str, Any] = {} if version is None else {"version": version}
        async with self._uow() as uow:
            found = await uow.live_config.find(limit=1, order_by="version", name=name, **which)
        return found[0] if found else None

    async def history(self, name: str, limit: int) -> list[LiveVersion]:
        async with self._uow() as uow:
            return await uow.live_config.find(limit=limit, order_by="version", name=name)

    async def add(self, entry: LiveVersion) -> None:
        async with self._uow() as uow:
            await uow.live_config.add(entry)  # name and version are unique together
            await uow.commit()


class FolderLiveStore:
    """`<path>/<name>/<version>.json`, readable. Processes on several machines need a disk that they share."""

    def __init__(self, path: str) -> None:
        self._root = Path(path)

    def _files(self, name: str) -> list[Path]:
        return sorted((self._root / quote(name, safe="")).glob("[0-9]*.json"))

    @staticmethod
    def _load(name: str, file: Path) -> LiveVersion:
        data: dict[str, Any] = json.loads(file.read_bytes())
        return LiveVersion(
            name,
            int(file.stem),
            data["value"],
            data["author"],
            created_at=datetime.fromisoformat(data["created_at"]),
        )

    async def newest(self) -> dict[str, int]:
        def look() -> dict[str, int]:
            names = [unquote(d.name) for d in self._root.glob("*") if d.is_dir()]
            return {name: int(files[-1].stem) for name in names if (files := self._files(name))}

        return await asyncio.to_thread(look)

    async def read(self, name: str, version: int | None = None) -> LiveVersion | None:
        def load() -> LiveVersion | None:
            files = [f for f in self._files(name) if version in (None, int(f.stem))]
            return self._load(name, files[-1]) if files else None

        return await asyncio.to_thread(load)

    async def history(self, name: str, limit: int) -> list[LiveVersion]:
        return await asyncio.to_thread(lambda: [self._load(name, f) for f in self._files(name)[::-1][:limit]])

    async def add(self, entry: LiveVersion) -> None:
        data = {"author": entry.author, "created_at": entry.created_at.isoformat(), "value": entry.value}
        file = self._root / quote(entry.name, safe="") / f"{entry.version:08}.json"
        if not await asyncio.to_thread(
            write_file, file, json.dumps(data, ensure_ascii=False, indent=1).encode(), new=True
        ):
            raise Conflict("somebody else made a change at the same time")


def live_store(s: LiveConfigSettings, uow: UowFactory) -> LiveStore:
    if s.backend == "filesystem":
        return FolderLiveStore(s.path)
    return DatabaseLiveStore(uow) if s.backend == "database" else MemoryLiveStore()
