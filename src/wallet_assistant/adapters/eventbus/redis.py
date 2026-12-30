from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any

from redis.asyncio import Redis

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.config.settings import EventBusSettings


class RedisEventBus:
    """One Redis Stream per run. Payloads are encrypted because they carry the conversation.

    Every open stream blocks a connection, so the bus must have a Redis client of its own.
    """

    def __init__(self, settings: EventBusSettings, cipher: Cipher, redis: Redis) -> None:
        self._redis, self._cipher, self._ttl = redis, cipher, settings.ttl_seconds

    async def start(self) -> None: ...

    async def publish(self, channel: str, event: RunEvent) -> str:
        async with self._redis.pipeline(transaction=False) as p:
            p.xadd(
                f"events:{channel}",
                {"t": event.type, "d": self._cipher.encrypt(event.data)},
                maxlen=20000,
                approximate=True,
            )
            p.expire(f"events:{channel}", self._ttl)
            entry_id = (await p.execute())[0]
        return entry_id.decode()

    async def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        position = after if after and re.fullmatch(r"\d+-\d+", after) else "0-0"
        while True:
            reply: Any = await self._redis.xread({f"events:{channel}": position}, count=100, block=2000)
            if not reply:
                yield None
                continue
            entries = next(iter(reply.values())) if isinstance(reply, dict) else reply[0][1]
            if entries and isinstance(entries[0], list):
                entries = entries[0]
            for entry_id, fields in entries:
                position = entry_id.decode()
                yield RunEvent(fields[b"t"].decode(), self._cipher.decrypt(fields[b"d"].decode()), position)

    async def last_id(self, channel: str) -> str | None:
        newest: Any = await self._redis.xrevrange(f"events:{channel}", count=1)
        return newest[0][0].decode() if newest else None

    async def forget(self, channels: list[str]) -> None:
        if channels:
            await self._redis.delete(*(f"events:{c}" for c in channels))

    async def ping(self) -> None:
        await self._redis.ping()  # type: ignore[misc]

    async def close(self) -> None:
        await self._redis.aclose()
