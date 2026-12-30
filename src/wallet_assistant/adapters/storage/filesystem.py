from __future__ import annotations

import asyncio
from pathlib import Path

from wallet_assistant.adapters.files import write_file
from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound
from wallet_assistant.domain.models import new_id


class FilesystemStorage:
    """Local disk or an NFS mount shared by the API and the workers."""

    def __init__(self, settings: StorageSettings) -> None:
        self._root = Path(settings.path).resolve()

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root) or path == self._root:
            raise ValueError("storage key escapes the storage root")
        return path

    async def start(self) -> None:
        await asyncio.to_thread(self._root.mkdir, parents=True, exist_ok=True)

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(write_file, self._path(key), data)

    async def get(self, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._path(key).read_bytes)
        except FileNotFoundError:
            raise NotFound("object not found") from None

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)

    async def ping(self) -> None:
        def check() -> None:
            probe = self._root / f".ping-{new_id()}"
            probe.touch()
            probe.unlink()

        await asyncio.to_thread(check)

    async def close(self) -> None: ...
