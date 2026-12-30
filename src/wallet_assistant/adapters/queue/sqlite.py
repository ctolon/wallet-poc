from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from wallet_assistant.adapters.sqlite_file import SqliteFile
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  topic TEXT, id TEXT, kind TEXT NOT NULL, ref_id TEXT NOT NULL, visible_at REAL NOT NULL,
  deliveries INTEGER NOT NULL DEFAULT 0, dead INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (topic, id)
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (topic, dead, visible_at)
"""
READY = "SELECT id FROM jobs WHERE topic = ? AND dead = 0 AND visible_at <= ? ORDER BY visible_at LIMIT 1"
TAKE = f"UPDATE jobs SET visible_at = ?, deliveries = deliveries + 1 WHERE topic = ? AND id = ({READY}) RETURNING id, kind, ref_id, deliveries"  # noqa: S608 - our own text


class SqliteQueue:
    """The queue of `postgres` in a file. A taken job is hidden for a while; if its worker dies it becomes visible again."""

    hidden_for = 30.0

    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings
        self._file = SqliteFile(Path(settings.path) / "queue.db", SCHEMA)

    async def start(self) -> None:
        await self._file.start()

    async def close(self) -> None:
        await self._file.close()

    async def ping(self) -> None:
        await self._file.ping()

    async def publish(self, job: Job) -> None:
        row = (self._s.topic, job.id, job.kind, job.ref_id, time.time())
        await self._file.write(
            lambda db: db.execute(
                "INSERT OR IGNORE INTO jobs (topic, id, kind, ref_id, visible_at) VALUES (?, ?, ?, ?, ?)", row
            )
        )

    async def _take(self) -> tuple[Any, ...] | None:
        now = time.time()
        if not await self._file.read(READY, self._s.topic, now):  # looking does not keep others from writing
            return None
        values = (now + self.hidden_for, self._s.topic, self._s.topic, now)
        return await self._file.write(lambda db: db.execute(TAKE, values).fetchone())

    async def consume(self, handler: JobHandler) -> None:
        while True:
            row = await self._take()
            if row is None:
                await asyncio.sleep(0.2)
                continue
            id_, kind, ref_id, deliveries = row
            try:
                await handler(Job(kind, ref_id, id_))
                change, values = "DELETE FROM jobs", ()
            except Exception:
                change = "UPDATE jobs SET dead = ?, visible_at = ?"
                values = (deliveries >= self._s.max_deliveries, time.time() + min(2**deliveries, 30))
            # Only if nobody else has taken it in the meantime.
            mine = (*values, self._s.topic, id_, deliveries)
            await self._file.write(
                lambda db, change=change, mine=mine: db.execute(
                    f"{change} WHERE topic = ? AND id = ? AND deliveries = ?", mine
                )
            )
