"""JavaScript for calculations: QuickJS compiled to WebAssembly, so code reaches neither the host nor the network."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic_ai import FunctionToolset

MEMORY = 64 * 2**20
MAX_OUTPUT = 20_000


def _shown(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _evaluate(code: str, seconds: int) -> str:
    from quickjs_rs import QuickJSError, Runtime

    printed: list[str] = []
    size = 0

    def write(*values: Any) -> None:
        nonlocal size
        if size < MAX_OUTPUT:
            printed.append(" ".join(_shown(v) for v in values)[:MAX_OUTPUT])
            size += len(printed[-1])

    async def run() -> str:
        with Runtime(memory_limit=MEMORY) as runtime, runtime.new_context(timeout=seconds) as context:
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
    return "\n".join(x for x in printed if x)[:MAX_OUTPUT] or "(no output)"


def javascript(seconds: int) -> FunctionToolset[Any]:
    async def run_javascript(code: str) -> str:
        """Run JavaScript and get what it prints with console.log, and the value of its last expression.

        Use it for calculations and for transforming data. There is no network, no file access, no require, and nothing
        is kept between calls. It stops after a few seconds.
        """
        return await asyncio.to_thread(_evaluate, code, seconds)

    return FunctionToolset([run_javascript])
