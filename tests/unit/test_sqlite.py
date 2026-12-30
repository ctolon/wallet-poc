"""Adapters in a SQLite file, used by several processes at once."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from wallet_assistant.adapters.cache.rate_limit import SqliteRateLimiter
from wallet_assistant.adapters.queue.sqlite import SqliteQueue
from wallet_assistant.adapters.sqlite_file import SqliteFile
from wallet_assistant.application.ports import Job
from wallet_assistant.config.settings import QueueSettings

COUNT = """
import asyncio, sys
from wallet_assistant.adapters.cache.rate_limit import SqliteRateLimiter
async def main():
    limiter = SqliteRateLimiter(sys.argv[1])
    await limiter.start()
    for _ in range(100):
        await limiter.hit("ada", 1000, 86400)
    await limiter.close()
asyncio.run(main())
"""


async def test_processes_that_start_together_share_a_file(tmp_path: Path) -> None:
    folder = tmp_path / "not" / "there"
    others = [
        subprocess.Popen([sys.executable, "-c", COUNT, str(folder)], stderr=subprocess.PIPE, text=True)
        for _ in range(4)
    ]
    for p in others:
        _, err = await asyncio.to_thread(p.communicate)
        assert p.returncode == 0, err
    limiter = SqliteRateLimiter(str(folder))
    await limiter.start()
    assert (await limiter.hit("ada", 401, 86400))[:2] == (True, 0)
    assert (await limiter.hit("ada", 401, 86400))[0] is False
    assert (await limiter.hit("grace", 401, 86400))[1] == 400
    await limiter.forget("ada", 86400)
    assert (await limiter.hit("ada", 401, 86400))[1] == 400
    await limiter.close()
    assert (folder / "limits.db").stat().st_mode & 0o077 == 0


async def test_a_failed_transaction_leaves_nothing(tmp_path: Path) -> None:
    file = SqliteFile(tmp_path / "x.db", "CREATE TABLE t (n INTEGER)")
    await file.start()

    def half(db: Any) -> None:
        db.execute("INSERT INTO t VALUES (1)")
        raise ValueError("in the middle")

    with pytest.raises(ValueError, match="in the middle"):
        await file.write(half)
    await file.write(lambda db: db.execute("INSERT INTO t VALUES (2)"))
    assert await file.read("SELECT n FROM t") == [(2,)]
    await file.close()
    with pytest.raises(RuntimeError):
        await file.read("SELECT 1")


async def test_the_job_of_a_dead_worker_comes_back(tmp_path: Path) -> None:
    settings, got = QueueSettings(backend="sqlite", path=str(tmp_path)), asyncio.Queue[str]()
    dead, alive = SqliteQueue(settings), SqliteQueue(settings)
    dead.hidden_for = 0.5
    await dead.start()
    await alive.start()
    await dead.publish(Job("k", "r"))
    assert await dead._take() and not await alive._take()  # pyright: ignore[reportPrivateUsage]

    async def handler(job: Job) -> None:
        got.put_nowait(job.ref_id)

    working = asyncio.create_task(alive.consume(handler))
    async with asyncio.timeout(10):
        assert await got.get() == "r"
    working.cancel()
    await asyncio.gather(working, return_exceptions=True)
    await dead.close()
    await alive.close()


async def test_vectors_of_another_length_are_refused(tmp_path: Path) -> None:
    pytest.importorskip("sqlite_vec")
    from wallet_assistant.adapters.vector.sqlite import SqliteVectorStore
    from wallet_assistant.application.ports import Chunk
    from wallet_assistant.config.settings import VectorSettings

    settings = VectorSettings(backend="sqlite", path=str(tmp_path))
    store = SqliteVectorStore(settings)
    await store.start(2)
    await store.upsert(
        [
            Chunk("a", "kb", "d", "zero", "a.txt", [0.0, 0.0]),
            Chunk("b", "kb", "d", "one", "a.txt", [1.0, 0.0]),
        ]
    )
    assert [(h.text, h.score) for h in await store.search(["kb"], [1.0, 0.0], 5)] == [
        ("one", 1.0),
        ("zero", 0.0),
    ]
    await store.close()
    with pytest.raises(RuntimeError, match="holds vectors with 2 dimensions"):
        await SqliteVectorStore(settings).start(3)
