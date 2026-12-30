from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import psycopg
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.tables import run_events as table
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.config.settings import EventBusSettings
from wallet_assistant.domain.models import now

log = logging.getLogger(__name__)
SIGNAL = "run_events"


class PostgresEventBus:
    """A table, and LISTEN/NOTIFY to say that there is something new in it. No other server is needed.

    Every piece of an answer is a transaction, so for many conversations at a time take redis or nats.
    """

    def __init__(self, settings: EventBusSettings, cipher: Cipher, engine: AsyncEngine) -> None:
        self._s, self._cipher, self._engine = settings, cipher, engine
        self._waiting: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._cleaned = time.monotonic()

    async def start(self) -> None:
        self._listener = asyncio.create_task(self._listen())

    async def _listen(self) -> None:
        url = self._engine.url.render_as_string(hide_password=False).replace(
            "postgresql+psycopg:", "postgresql:", 1
        )
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(url, autocommit=True) as c:
                    await c.execute(f"LISTEN {SIGNAL}")
                    async for note in c.notifies():
                        for waiter in self._waiting.get(note.payload, ()):
                            waiter.set()
            except psycopg.Error as e:  # subscribers look by themselves every second
                log.warning("lost the connection for live events", extra={"reason": type(e).__name__})
                await asyncio.sleep(1)

    async def publish(self, channel: str, event: RunEvent) -> str:
        values = {
            "channel": channel,
            "type": event.type,
            "data": self._cipher.encrypt(event.data),
            "created_at": now(),
        }
        async with self._engine.begin() as c:
            # Numbers are given out before the commit; without the lock a reader could pass over a slower writer.
            await c.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:c, 1))"), {"c": channel})
            id_ = (await c.execute(table.insert().values(values).returning(table.c.id))).scalar_one()
            await c.execute(sa.select(sa.func.pg_notify(SIGNAL, channel)))
            if time.monotonic() - self._cleaned > 60:
                self._cleaned = time.monotonic()
                await c.execute(
                    table.delete().where(table.c.created_at < now() - timedelta(seconds=self._s.ttl_seconds))
                )
        return str(id_)

    async def _after(self, channel: str, position: int) -> list[Any]:
        query = (
            sa.select(table)
            .where(table.c.channel == channel, table.c.id > position)
            .order_by(table.c.id)
            .limit(500)
        )
        async with self._engine.connect() as c:
            return list((await c.execute(query)).all())

    async def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        position, news = int(after) if after and after.isdigit() else 0, asyncio.Event()
        self._waiting[channel].add(news)
        try:
            while True:
                news.clear()
                rows = await self._after(channel, position)
                for row in rows:
                    position = row.id
                    yield RunEvent(row.type, self._cipher.decrypt(row.data), str(row.id))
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
        async with self._engine.connect() as c:
            found = (
                await c.execute(sa.select(sa.func.max(table.c.id)).where(table.c.channel == channel))
            ).scalar()
        return str(found) if found else None

    async def forget(self, channels: list[str]) -> None:
        if channels:
            async with self._engine.begin() as c:
                await c.execute(table.delete().where(table.c.channel.in_(channels)))

    async def ping(self) -> None:
        async with self._engine.connect() as c:
            await c.execute(sa.text("SELECT 1"))

    async def close(self) -> None:
        self._listener.cancel()
        await asyncio.gather(self._listener, return_exceptions=True)
