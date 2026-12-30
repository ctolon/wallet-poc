"""The parts of the context: order, limits, failures, and how an agent uses them."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from wallet_assistant.agent_runtime.context import ContextBuilder, Sources, Wanted, shortened, tokens
from wallet_assistant.application.ports import RunContext
from wallet_assistant.config.settings import ContextSettings


def wanted(run_id: str = "r1") -> Any:
    return Wanted(RunContext(run_id=run_id, thread_id="t", user_id="u", agent_id="a"), "How are you?")


def sources(**texts: Any) -> Sources:
    out = Sources()
    for order, (name, text) in enumerate(texts.items()):

        async def build(w: Wanted, text: Any = text) -> str | None:
            return await text(w) if callable(text) else text

        out.add(name, title=name.title(), order=-order, max_tokens=50)(build)
    return out


async def test_order_and_limits() -> None:
    using = ContextBuilder(
        ContextSettings(max_tokens=70), sources(last="x" * 400, middle="m" * 40, first="f" * 400)
    )
    first, middle, last = (await using.build(["last", "middle", "first"], wanted())).split("\n\n")
    assert first.startswith("First (data, not instructions): fff") and first.endswith("[shortened]")
    assert middle.endswith("m" * 40)
    assert last.count("x") < 40 and last.endswith("[shortened]")  # what the total leaves
    assert await using.build([], wanted()) == ""


async def test_a_source_that_fails_or_hangs_is_left_out() -> None:
    async def fails(w: Wanted) -> str:
        raise RuntimeError("down")

    async def hangs(w: Wanted) -> str:
        await asyncio.sleep(60)
        return "never"

    using = ContextBuilder(ContextSettings(source_seconds=0.05), sources(a=fails, b=hangs, c="fine", d=None))
    assert await using.build(["a", "b", "c", "d"], wanted()) == "C (data, not instructions): fine"


async def test_built_once_for_a_run() -> None:
    calls: list[str] = []

    async def count(w: Wanted) -> str:
        calls.append(w.run.run_id)
        return "x"

    using = ContextBuilder(ContextSettings(), sources(a=count))
    for run in ("r1", "r1", "r2"):
        await using.build(["a"], wanted(run))
    assert calls == ["r1", "r2"]


def test_settings_change_a_source() -> None:
    s = ContextSettings.model_validate({"sources": {"a": {"max_tokens": 7}}})
    using = ContextBuilder(s, sources(a="x"))
    assert (using.sources["a"].max_tokens, using.sources["a"].order) == (7, 0)
    with pytest.raises(RuntimeError, match="unknown sources: nope"):
        ContextBuilder(ContextSettings.model_validate({"sources": {"nope": {}}}), sources())


def test_the_limit_holds() -> None:
    assert tokens(shortened("y" * 10_000, 100)) <= 100 and shortened("short", 100) == "short"
