from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from pathlib import Path

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.sqlite_file import SqliteFile
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.config.settings import EventBusSettings

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, type TEXT NOT NULL, data TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS events_channel ON events (channel, id);
CREATE INDEX IF NOT EXISTS events_age ON events (created_at)
"""


class SqliteEventBus:
    """Events in a file. While somebody listens, each process looks 20 times a second for what the others wrote."""

    look_every = 0.05

    def __init__(self, settings: EventBusSettings, cipher: Cipher) -> None:
        self._s, self._cipher = settings, cipher
        self._file = SqliteFile(Path(settings.path) / "events.db", SCHEMA)
        self._waiting: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._cleaned = time.monotonic()

    async def start(self) -> None:
        await self._file.start()
        self._looking = asyncio.create_task(self._look())

    async def _look(self) -> None:
        seen = 0
        while True:
            await asyncio.sleep(self.look_every)
            if not self._waiting:
                continue
            try:
                for id_, channel in await self._file.read(
                    "SELECT max(id), channel FROM events WHERE id > ? GROUP BY channel", seen
                ):
                    seen = max(seen, id_)
                    self._wake(channel)
            except sqlite3.Error as e:  # subscribers look by themselves every second
                log.warning("cannot read the live events", extra={"reason": type(e).__name__})
                await asyncio.sleep(1)

    def _wake(self, channel: str) -> None:
        for waiter in self._waiting.get(channel, ()):
            waiter.set()

    async def publish(self, channel: str, event: RunEvent) -> str:
        row = (channel, event.type, self._cipher.encrypt(event.data), time.time())
        clean = time.monotonic() - self._cleaned > 60
        if clean:
            self._cleaned = time.monotonic()

        def write(db: sqlite3.Connection) -> int:
            if clean:
                db.execute("DELETE FROM events WHERE created_at < ?", (time.time() - self._s.ttl_seconds,))
            return db.execute(
                "INSERT INTO events (channel, type, data, created_at) VALUES (?, ?, ?, ?) RETURNING id", row
            ).fetchone()[0]

        id_ = await self._file.write(write)
        self._wake(channel)
        return str(id_)

    async def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        position, news = int(after) if after and after.isdigit() else 0, asyncio.Event()
        self._waiting[channel].add(news)
        try:
            while True:
                news.clear()
                rows = await self._file.read(
                    "SELECT id, type, data FROM events WHERE channel = ? AND id > ? ORDER BY id LIMIT 500",
                    channel,
                    position,
                )
                for id_, type_, data in rows:
                    position = id_
                    yield RunEvent(type_, self._cipher.decrypt(data), str(id_))
                if not rows:
                    try:
                        async with asyncio.timeout(1):
                            await news.wait()
                    except TimeoutError:
                        yield None
        finally:
            self._waiting[channel].discard(news)
            if not self._waiting[channel]:
                del self._waiting[channel]

    async def last_id(self, channel: str) -> str | None:
        found = (await self._file.read("SELECT max(id) FROM events WHERE channel = ?", channel))[0][0]
        return str(found) if found else None

    async def forget(self, channels: list[str]) -> None:
        if channels:
            await self._file.write(
                lambda db: db.executemany("DELETE FROM events WHERE channel = ?", [(c,) for c in channels])
            )

    async def ping(self) -> None:
        await self._file.ping()

    async def close(self) -> None:
        self._looking.cancel()
        await asyncio.gather(self._looking, return_exceptions=True)
        await self._file.close()
