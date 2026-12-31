"""What happens inside a run, for the playground and `wallet-assistant-admin chat`: `trace.*` events.

They carry prompts, arguments and results in full, so they exist only with features.playground, for operators, or with
features.debug, for the user whose run it is. Everything else about a run is in the ordinary events.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from typing import Any, Protocol

from wallet_assistant.application.ports import RunEvent

current: ContextVar[Callable[[RunEvent], None] | None] = ContextVar("trace", default=None)
LONGEST = 20_000


report: ContextVar[Callable[[RunEvent], None] | None] = ContextVar("report", default=None)
"""Where parts that only see a tool call send events of the run."""

counts: ContextVar[Callable[[RunEvent], None] | None] = ContextVar("counts", default=None)
"""Who adds up what the models of a run use. Empty where somebody else does."""


def used(given: int, written: int) -> None:
    """After a request to a model that the events of the agent do not show, such as a judge or whoever writes the summary."""
    if send := counts.get():
        send(RunEvent("usage", {"input_tokens": given, "output_tokens": written, "model_calls": 1}))


class Progress(Protocol):
    async def __call__(self, progress: float, total: float | None, message: str | None) -> None: ...


def progress(tool: str, call_id: str | None) -> Progress:
    """How far a long call is, as an MCP server tells it."""
    send, last = report.get(), 0.0

    async def told(progress: float, total: float | None, message: str | None) -> None:
        nonlocal last
        if send and time.monotonic() - last >= 0.5:  # some servers report every step of a loop
            last = time.monotonic()
            send(
                RunEvent(
                    "tool.progress",
                    {
                        "tool": tool,
                        "call_id": call_id,
                        "progress": progress,
                        "total": total,
                        "message": (message or "")[:300],
                    },
                )
            )

    return told


def short(text: str, most: int = LONGEST) -> str:
    return text if len(text) <= most else f"{text[:most]}\n[{len(text) - most} more characters]"


def note(kind: str, **data: Any) -> None:
    if report := current.get():
        report(RunEvent(f"trace.{kind}", {"at": time.time(), **data}))


class ModelCall:
    """One request to a model: what it was sent, what it thought, how long it took."""

    _count = 0

    def __init__(
        self,
        model: str,
        prompt: Callable[[], Iterable[tuple[str, str]]],
        tools: Callable[[], list[str]],
        masked: bool,
    ) -> None:
        ModelCall._count += 1
        self._id, self._started, self._on = (
            f"m{ModelCall._count}",
            time.monotonic(),
            current.get() is not None,
        )
        if self._on:
            parts = [*prompt()]
            size = {"system": 0, "conversation": 0}
            for role, text in parts:
                size["system" if role == "system" else "conversation"] += len(text) // 4
            sent = [{"role": role, "text": short(text, 4000)} for role, text in parts]
            note(
                "model.started",
                id=self._id,
                model=model,
                prompt=sent[-60:],
                messages=len(sent),
                tools=tools(),
                masked=masked,
                tokens=size,
            )

    def thought(self, text: str) -> None:
        if text and self._on:
            note("reasoning", id=self._id, text=text)

    def finished(self, input_tokens: int, output_tokens: int) -> None:
        if self._on:
            note(
                "model.completed",
                id=self._id,
                seconds=round(time.monotonic() - self._started, 3),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

    def failed(self, error: BaseException) -> None:
        if self._on:
            note(
                "model.failed",
                id=self._id,
                seconds=round(time.monotonic() - self._started, 3),
                error=type(error).__name__,
            )
