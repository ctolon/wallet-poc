"""Reaching outside while an agent thinks inside a Temporal workflow (`queue.temporal_mode: workflow`).

Code in a workflow is run again to rebuild its state, and has no network of its own. What it reads or writes therefore goes
through `outside`: Temporal keeps the result, and a repetition gets that instead of doing the work again. Everywhere else the
call is simply made.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from typing import Any

Call = Callable[[], Awaitable[Any]]
Reach = Callable[[str, Any, Call], Awaitable[Any]]
"""What to call it in Temporal, the type of the result, and the work."""

current_reach: ContextVar[Reach | None] = ContextVar("current_reach", default=None)


building_inside: ContextVar[bool] = ContextVar("building_inside", default=False)
"""Whether the agent that is being built will think inside a workflow."""


async def outside(name: str, kind: Any, call: Call) -> Any:
    reach = current_reach.get()
    return await (reach(name, kind, call) if reach else call())


class Outside:
    """Stands for an object whose methods read or write. `kinds` has the type of each method's result."""

    def __init__(self, wrapped: Any, name: str, kinds: Mapping[str, Any]) -> None:
        self._wrapped, self._name, self._kinds = wrapped, name, kinds

    def __getattr__(self, method: str) -> Any:
        found = getattr(self._wrapped, method)
        if method not in self._kinds:
            return found

        async def call(*args: Any, **kwargs: Any) -> Any:
            return await outside(
                f"{self._name}: {method}", self._kinds[method], lambda: found(*args, **kwargs)
            )

        return call
