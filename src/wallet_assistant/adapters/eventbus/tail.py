from __future__ import annotations

import asyncio
import json
import logging
import time
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import AsyncIterator

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.config.settings import EventBusSettings
from wallet_assistant.domain.models import new_id

log = logging.getLogger(__name__)


class TailEventBus(ABC):
    """For brokers that keep one long log and cannot look up a single run in it, such as Kafka.

    Every process follows the whole log and keeps `eventbus.ttl_seconds` of it in memory. That is right when the broker
    is there anyway. When you may choose, take redis or nats: they read only what a client asks for.
    """

    def __init__(self, settings: EventBusSettings, cipher: Cipher) -> None:
        self._s, self._cipher = settings, cipher
        self._events: dict[str, list[tuple[int, float, RunEvent]]] = defaultdict(list)
        self._changed = asyncio.Condition()
        self._sent: dict[str, asyncio.Future[str]] = {}
        self._position: int | None = None

    @abstractmethod
    async def _connect(self) -> None: ...

    @abstractmethod
    async def _send(self, body: bytes) -> None: ...

    @abstractmethod
    def _follow(self, after: int | None) -> AsyncIterator[tuple[int, bytes]]:
        """Everything after a position, or since `ttl_seconds` ago, and then what comes. Ends only with an error."""

    async def start(self) -> None:
        await self._connect()
        self._task = asyncio.create_task(self._keep_following())
        async with asyncio.timeout(60):
            await self.publish(
                "", RunEvent("started", {})
            )  # seen again means that everything older is here too

    async def _keep_following(self) -> None:
        while True:
            try:
                async for position, body in self._follow(self._position):
                    self._position = position
                    await self._take(position, body)
            except Exception as e:
                log.warning("lost the live events, connecting again", extra={"reason": type(e).__name__})
            await asyncio.sleep(1)

    async def _take(self, position: int, body: bytes) -> None:
        m = json.loads(body)
        async with self._changed:
            if m["t"] == "forget":
                for channel in self._cipher.decrypt(m["d"])["channels"]:
                    self._events.pop(channel, None)
            elif m["c"]:
                event = RunEvent(m["t"], self._cipher.decrypt(m["d"]), str(position))
                self._events[m["c"]].append((position, time.monotonic(), event))
            old = time.monotonic() - self._s.ttl_seconds
            while (first := next(iter(self._events), None)) and self._events[first][-1][1] < old:
                del self._events[first]
            self._changed.notify_all()
        if (mine := self._sent.pop(m["n"], None)) and not mine.done():
            mine.set_result(str(position))

    async def publish(self, channel: str, event: RunEvent) -> str:
        nonce = new_id()
        seen = self._sent[nonce] = asyncio.get_running_loop().create_future()
        try:
            await self._send(
                json.dumps(
                    {"n": nonce, "c": channel, "t": event.type, "d": self._cipher.encrypt(event.data)}
                ).encode()
            )
            return await seen
        finally:
            self._sent.pop(nonce, None)

    async def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        position = int(after) if after and after.isdigit() else -1
        while True:
            for at, _, event in [x for x in self._events.get(channel, ()) if x[0] > position]:
                position = at
                yield event
            try:
                async with asyncio.timeout(1), self._changed:
                    if not any(x[0] > position for x in self._events.get(channel, ())):
                        await self._changed.wait()
            except TimeoutError:
                yield None

    async def last_id(self, channel: str) -> str | None:
        found = self._events.get(channel)
        return str(found[-1][0]) if found else None

    async def forget(self, channels: list[str]) -> None:
        """The broker keeps its copy, encrypted, until its time is over."""
        if channels:
            await self.publish("", RunEvent("forget", {"channels": channels}))

    async def close(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
