"""Your own capabilities. Register one here by name; an agent switches it on with `plugins: [name]`.

Ready-made ones from pydantic_ai.capabilities and pydantic_ai_harness fit as well: return e.g. `DetectLoops()`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability

log = logging.getLogger(__name__)

PLUGINS: dict[str, Callable[[], AbstractCapability[Any]]] = {}


def plugin(name: str) -> Callable[[Callable[[], Any]], Callable[[], Any]]:
    def register(factory: Callable[[], Any]) -> Callable[[], Any]:
        PLUGINS[name] = factory
        return factory

    return register


@plugin("log_tool_times")
@dataclass
class LogToolTimes(AbstractCapability[Any]):
    """An example: writes the duration of every tool call to the log."""

    async def wrap_tool_execute(self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any) -> Any:
        started = time.perf_counter()
        try:
            return await handler(args)
        finally:
            seconds = round(time.perf_counter() - started, 3)
            log.info("tool call", extra={"tool": call.tool_name, "seconds": seconds})
