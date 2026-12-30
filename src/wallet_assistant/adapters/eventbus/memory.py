from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

from wallet_assistant.application.ports import RunEvent


class MemoryEventBus:
    """Single process only: development and tests."""

    def __init__(self, *_: Any, idle_seconds: float = 1.0) -> None:
        self._events: dict[str, list[RunEvent]] = defaultdict(list)
        self._changed = asyncio.Condition()
        self._idle = idle_seconds

    async def start(self) -> None: ...
    async def publish(self, channel: str, event: RunEvent) -> str:
        async with self._changed:
            stored = replace(event, id=str(len(self._events[channel]) + 1))
            self._events[channel].append(stored)
            self._changed.notify_all()
        return stored.id

    async def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        position = int(after) if after and after.isdigit() else 0
        while True:
            events = self._events[channel]
            if position < len(events):
                position += 1
                yield events[position - 1]
                continue
            try:
                async with asyncio.timeout(self._idle), self._changed:
                    if position >= len(self._events[channel]):
                        await self._changed.wait()
            except TimeoutError:
                yield None

    async def last_id(self, channel: str) -> str | None:
        return str(len(self._events[channel])) if self._events.get(channel) else None

    async def forget(self, channels: list[str]) -> None:
        for c in channels:
            self._events.pop(c, None)

    async def ping(self) -> None: ...
    async def close(self) -> None: ...
