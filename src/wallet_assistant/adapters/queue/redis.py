from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings
from wallet_assistant.domain.models import new_id

log = logging.getLogger(__name__)


class RedisQueue:
    """Redis Streams consumer group. Failed or abandoned entries are reclaimed after `idle_ms`."""

    idle_ms = 10_000

    def __init__(self, settings: QueueSettings, redis: Redis) -> None:
        self._s, self._redis, self._name = settings, redis, new_id()
        self._stream, self._dead = f"queue:{settings.topic}", f"queue:{settings.topic}:dead"

    async def start(self) -> None:
        try:
            await self._redis.xgroup_create(self._stream, self._s.group, id="0", mkstream=True)
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def publish(self, job: Job) -> None:
        await self._redis.xadd(self._stream, {"job": encode(job)})

    async def consume(self, handler: JobHandler) -> None:
        while True:
            try:
                for entry_id, fields in await self._next():
                    await self._handle(entry_id, fields, handler)
            except RedisError as e:
                log.warning("cannot read the queue", extra={"reason": str(e)[:200]})
                await asyncio.sleep(1)
                if "NOGROUP" in str(e):  # an emptied or replaced server knows nothing of the group
                    with contextlib.suppress(RedisError):
                        await self.start()

    async def _next(self) -> list[Any]:
        reply: Any = await self._redis.xautoclaim(
            self._stream, self._s.group, self._name, min_idle_time=self.idle_ms, count=1
        )
        if claimed := [e for e in reply[1] if e[1]]:
            return claimed
        new: Any = await self._redis.xreadgroup(
            self._s.group, self._name, {self._stream: ">"}, count=1, block=1000
        )
        if not new:
            return []
        streams = new.values() if isinstance(new, dict) else [entries for _, entries in new]
        flat = [e for entries in streams for e in entries]
        return flat[0] if flat and isinstance(flat[0], list) else flat

    async def _handle(self, entry_id: Any, fields: dict[Any, Any], handler: JobHandler) -> None:
        raw: Any = fields.get(b"job") or fields.get("job")
        try:
            await handler(decode(raw))
        except Exception:
            pending: Any = await self._redis.xpending_range(
                self._stream, self._s.group, entry_id, entry_id, 1
            )
            if pending and pending[0]["times_delivered"] < self._s.max_deliveries:
                return  # stays pending and is reclaimed later
            await self._redis.xadd(self._dead, {"job": raw})
        await self._redis.xack(self._stream, self._s.group, entry_id)
        await self._redis.xdel(self._stream, entry_id)

    async def ping(self) -> None:
        await self._redis.ping()  # type: ignore[misc]

    async def close(self) -> None: ...
