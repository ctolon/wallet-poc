"""How many subagents of one answer work at the same time."""

from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager, nullcontext
from contextvars import ContextVar
from typing import Any

Slots = AbstractAsyncContextManager[Any]

current_slots: ContextVar[Slots | None] = ContextVar("current_slots", default=None)


def slots(most: int) -> Slots | None:
    return asyncio.Semaphore(most) if most else None


def slot() -> Slots:
    """To be held while a subagent works. Subagents have no subagents, so nobody waits for a place it holds itself."""
    return current_slots.get() or nullcontext()
