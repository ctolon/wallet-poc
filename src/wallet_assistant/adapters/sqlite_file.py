"""One SQLite file of an adapter, for any number of processes on one machine. Needs no package: Python brings SQLite."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

WAIT_SECONDS = 30


class SqliteFile:
    """All work of a process happens in one thread, one transaction after the other. Other processes wait for their turn.

    The file has to be on a local disk: the locks of SQLite do not work on NFS.
    """

    def __init__(
        self, file: Path, schema: str, prepare: Callable[[sqlite3.Connection], None] | None = None
    ) -> None:
        self._file, self._schema, self._prepare = file, schema, prepare
        self._thread = ThreadPoolExecutor(1, thread_name_prefix=f"sqlite-{file.stem}")
        self._db: sqlite3.Connection | None = None

    async def _do[T](self, work: Callable[[], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._thread, work)

    @property
    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError(f"{self._file} is not open")
        return self._db

    async def start(self) -> None:
        def connect() -> None:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.touch(mode=0o600)
            db = sqlite3.connect(self._file, timeout=WAIT_SECONDS, isolation_level=None)
            until = time.monotonic() + WAIT_SECONDS
            while True:  # SQLite does not wait by itself when several processes set up a new file
                try:
                    db.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError:
                    if time.monotonic() > until:
                        raise
                    time.sleep(0.05)
            db.execute("PRAGMA synchronous=NORMAL")
            if self._prepare:
                self._prepare(db)
            for statement in filter(str.strip, self._schema.split(";")):
                db.execute(statement)
            self._db = db

        await self._do(connect)

    async def read(self, query: str, *values: Any) -> list[tuple[Any, ...]]:
        return await self._do(lambda: self._open.execute(query, values).fetchall())

    async def write[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        """`work` as one transaction."""

        def run() -> T:
            db = self._open
            db.execute("BEGIN IMMEDIATE")
            try:
                result = work(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

        return await self._do(run)

    async def ping(self) -> None:
        await self.read("SELECT 1")

    async def close(self) -> None:
        def end() -> None:
            if self._db:
                self._db.close()
                self._db = None

        await self._do(end)
        self._thread.shutdown(wait=False)
