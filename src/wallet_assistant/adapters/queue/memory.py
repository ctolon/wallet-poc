from __future__ import annotations

import asyncio

from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings


class MemoryQueue:
    """Single process only: development and tests."""

    def __init__(self, settings: QueueSettings) -> None:
        self._queue: asyncio.Queue[tuple[Job, int]] = asyncio.Queue()
        self._max = settings.max_deliveries
        self.dead: list[Job] = []

    async def start(self) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...

    async def publish(self, job: Job) -> None:
        self._queue.put_nowait((job, 1))

    async def consume(self, handler: JobHandler) -> None:
        while True:
            job, delivery = await self._queue.get()
            try:
                await handler(job)
            except Exception:
                if delivery >= self._max:
                    self.dead.append(job)
                else:
                    self._queue.put_nowait((job, delivery + 1))
                    await asyncio.sleep(0.05)
