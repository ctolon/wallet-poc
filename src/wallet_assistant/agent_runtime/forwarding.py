"""The run being executed, for parts that only see a tool call, and the client's headers they may pass on."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from contextvars import ContextVar

from wallet_assistant.application.client_headers import select
from wallet_assistant.application.ports import RunContext

current_run: ContextVar[RunContext | None] = ContextVar("current_run", default=None)


def forwarded(patterns: Collection[str], own: Iterable[str] = ()) -> dict[str, str]:
    """What the client sent and this system may see. `own` names headers from the configuration, which a client cannot replace."""
    run, taken = current_run.get(), {name.lower() for name in own}
    if not run or not patterns:
        return {}
    return {k: v for k, v in select(run.client_headers, patterns).items() if k not in taken}
