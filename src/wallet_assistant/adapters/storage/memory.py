from __future__ import annotations

from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound


class MemoryStorage:
    def __init__(self, settings: StorageSettings) -> None:
        self._data: dict[str, bytes] = {}

    async def start(self) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self._data[key] = data

    async def get(self, key: str) -> bytes:
        if key not in self._data:
            raise NotFound("object not found")
        return self._data[key]

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)
