"""JavaScript for calculations: QuickJS compiled to WebAssembly, so code reaches neither the host nor the network."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic_ai import FunctionToolset

from wallet_assistant.config.settings import AgentSettings


def _shown(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _evaluate(code: str, limits: AgentSettings) -> str:
    from quickjs_rs import QuickJSError, Runtime

    printed: list[str] = []
    size, most = 0, limits.code_output

    def write(*values: Any) -> None:
        nonlocal size
        if size < most:
            printed.append(" ".join(_shown(v) for v in values)[:most])
            size += len(printed[-1])

    async def run() -> str:
        with (
            Runtime(memory_limit=limits.code_memory_mb * 2**20) as runtime,
            runtime.new_context(timeout=limits.code_seconds) as context,
        ):
            context.register("__write", write)
            context.eval(
                "globalThis.console = { log: __write, info: __write, warn: __write, error: __write }"
            )
            result = await context.eval_async(code)
            return "" if result is None else _shown(result)

    try:
        # Its own thread and loop: a long calculation must not hold up the other conversations.
        printed.append(asyncio.run(run()))
    except QuickJSError as e:
        printed.append(f"{type(e).__name__}: {e}")
    return "\n".join(x for x in printed if x)[:most] or "(no output)"


def javascript(limits: AgentSettings) -> FunctionToolset[Any]:
    async def run_javascript(code: str) -> str:
        """Run JavaScript and get what it prints with console.log, and the value of its last expression.

        Use it for calculations and for transforming data. There is no network, no file access, no require, and nothing
        is kept between calls. It stops after a few seconds.
        """
        return await asyncio.to_thread(_evaluate, code, limits)

    return FunctionToolset([run_javascript], id="javascript")
