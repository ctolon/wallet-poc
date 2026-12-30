from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

from wallet_assistant.adapters.sqlite_file import SqliteFile

_SCRIPT = (
    "local n = redis.call('INCR', KEYS[1]) if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end return n"
)


class RedisRateLimiter:
    """Fixed window shared by every API process."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int, int]:
        t = int(time.time())
        reset = window_seconds - t % window_seconds
        count: Any = await self._redis.eval(_SCRIPT, 1, f"rl:{key}:{t // window_seconds}", window_seconds)  # type: ignore[misc]
        return int(count) <= limit, max(limit - int(count), 0), reset

    async def forget(self, key: str, window_seconds: int) -> None:
        await self._redis.delete(f"rl:{key}:{int(time.time()) // window_seconds}")


class SqliteRateLimiter:
    """Shared by every process on one machine."""

    def __init__(self, folder: str) -> None:
        schema = "CREATE TABLE IF NOT EXISTS hits (key TEXT, until INTEGER, count INTEGER NOT NULL, PRIMARY KEY (key, until)); CREATE INDEX IF NOT EXISTS hits_until ON hits (until)"
        self._file = SqliteFile(Path(folder) / "limits.db", schema)

    async def start(self) -> None:
        await self._file.start()

    async def close(self) -> None:
        await self._file.close()

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int, int]:
        t = int(time.time())
        reset = window_seconds - t % window_seconds

        def count(db: sqlite3.Connection) -> int:
            db.execute("DELETE FROM hits WHERE until <= ?", (t,))
            query = "INSERT INTO hits VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET count = count + 1 RETURNING count"
            return db.execute(query, (key, t + reset)).fetchone()[0]

        found = await self._file.write(count)
        return found <= limit, max(limit - found, 0), reset

    async def forget(self, key: str, window_seconds: int) -> None:
        await self._file.write(lambda db: db.execute("DELETE FROM hits WHERE key = ?", (key,)))


class MemoryRateLimiter:
    def __init__(self) -> None:
        self._counts: dict[tuple[str, int], int] = {}

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int, int]:
        t = int(time.time())
        window = t // window_seconds
        self._counts = {k: v for k, v in self._counts.items() if k[1] >= window}
        count = self._counts[(key, window)] = self._counts.get((key, window), 0) + 1
        return count <= limit, max(limit - count, 0), window_seconds - t % window_seconds

    async def forget(self, key: str, window_seconds: int) -> None:
        self._counts.pop((key, int(time.time()) // window_seconds), None)
