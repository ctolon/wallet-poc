from __future__ import annotations

import json
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

from sse_starlette import EventSourceResponse, ServerSentEvent

from wallet_assistant.application.runs import approval_view
from wallet_assistant.bootstrap import Container
from wallet_assistant.domain.errors import RateLimited
from wallet_assistant.domain.models import Principal, Run, RunStatus, Scope


async def run_view(c: Container, run: Run) -> dict[str, Any]:
    fields = (
        "id",
        "thread_id",
        "agent_id",
        "agent_version",
        "status",
        "output",
        "error",
        "usage",
        "sources",
        "metadata",
        "created_at",
        "started_at",
        "finished_at",
    )
    out = {k: getattr(run, k) for k in fields}
    out["approvals"] = (
        [approval_view(a) for a in await c.runs.approvals(run.id)]
        if run.status == RunStatus.INTERRUPTED
        else []
    )
    return out


_open_streams: Counter[tuple[str, str | None]] = Counter()


def stream_run(c: Container, p: Principal, run_id: str, after: str | None = None) -> EventSourceResponse:
    async def events() -> AsyncIterator[ServerSentEvent]:
        sees_steps = p.has(Scope.AGENTS_WRITE) or c.settings.features.debug
        async for e in c.runs.events(p, run_id, after):
            if e.type.startswith("trace.") and not sees_steps:
                continue
            data = json.dumps({"run_id": run_id, **e.data}, ensure_ascii=False, default=str)
            yield ServerSentEvent(data, event=e.type, id=e.id or None)

    return EventSourceResponse(
        counted(c, p, events()), headers={"X-Run-Id": run_id, "X-Accel-Buffering": "no"}, ping=15
    )


def check_streams(c: Container, p: Principal) -> None:
    """Every open stream holds a connection to the event bus, so one user may only have a few."""
    if (
        c.settings.features.rate_limit
        and _open_streams[(p.subject, p.user_id)] >= c.settings.rate_limit.concurrent_streams
    ):
        raise RateLimited("too many open streams", headers={"Retry-After": "5"})


async def counted[T](c: Container, p: Principal, items: AsyncIterator[T]) -> AsyncIterator[T]:
    who = (p.subject, p.user_id)
    _open_streams[who] += 1
    try:
        async for item in items:
            yield item
    finally:
        _open_streams[who] -= 1
        if not _open_streams[who]:
            del _open_streams[who]
