from __future__ import annotations

from pathlib import Path

from wallet_assistant.adapters.sqlite_file import SqliteFile
from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound


class SqliteStorage:
    """Uploaded files in one file, for one machine. The space of deleted ones is used again, but the file does not shrink."""

    def __init__(self, settings: StorageSettings) -> None:
        self._file = SqliteFile(
            Path(settings.path) / "files.db",
            "CREATE TABLE IF NOT EXISTS objects (key TEXT PRIMARY KEY, data BLOB NOT NULL)",
        )

    async def start(self) -> None:
        await self._file.start()

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await self._file.write(
            lambda db: db.execute("INSERT OR REPLACE INTO objects (key, data) VALUES (?, ?)", (key, data))
        )

    async def get(self, key: str) -> bytes:
        found = await self._file.read("SELECT data FROM objects WHERE key = ?", key)
        if not found:
            raise NotFound("object not found")
        return found[0][0]

    async def delete(self, key: str) -> None:
        await self._file.write(lambda db: db.execute("DELETE FROM objects WHERE key = ?", (key,)))

    async def ping(self) -> None:
        await self._file.ping()

    async def close(self) -> None:
        await self._file.close()
