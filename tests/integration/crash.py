"""A worker that ends in the middle of a run, and another one that takes over."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from tests.conftest import Client
from wallet_assistant.domain.models import Principal, now


class Death:
    """The process ends at a certain place, once."""

    def __init__(self) -> None:
        self.came = asyncio.Event()

    async def __call__(self) -> None:
        if not self.came.is_set():
            self.came.set()
            await asyncio.Future()  # nothing after this happens any more


async def dies_and_recovers(api: Client, user: str, run: dict[str, Any], death: Any) -> dict[str, Any]:
    """The user approves, the worker dies where `death` says, and the next one works on it to its end."""
    runs = api.c.runs
    who = Principal("t", "t", frozenset({"admin"}), user)
    await runs.resume(
        who, run["id"], [{"approval_id": a["id"], "type": "approve"} for a in run["approvals"]], enqueue=False
    )
    victim = asyncio.create_task(runs._work(await runs.claim(run["id"]), {}))
    await asyncio.wait_for(death.came.wait(), 10)
    victim.cancel()
    api.c.actions._inflight.clear()  # the next process knows nothing of the call
    api.c.actions._sending.clear()
    async with api.c.uow() as uow:
        await uow.runs.cas(run["id"], {}, lease_until=now() - timedelta(seconds=1), lease_owner="dead")
        await uow.commit()
    await runs.recover()
    return await api.until(api.as_(user), run["id"], "succeeded", "failed", "interrupted", seconds=20)
