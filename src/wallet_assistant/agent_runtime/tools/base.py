"""How tools are registered. Descriptions are for the model; user identity comes from the run context."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from typing import Any

import httpx
from pydantic import TypeAdapter
from pydantic_ai import RunContext as AgentContext
from pydantic_ai import Tool
from pydantic_core import core_schema

from wallet_assistant.application.actions import ActionService, Target, current_flow_call, tool_error
from wallet_assistant.application.ports import RunContext, RunEvent, UowFactory
from wallet_assistant.config.settings import Backoff, Settings
from wallet_assistant.domain.errors import (
    ActionUnresolved,
    AgentburstError,
    ArgumentsChanged,
    NeedsOperator,
    OutcomeUnknown,
    Unavailable,
)

log = logging.getLogger(__name__)
FAILURES = (Unavailable, OSError, TimeoutError, httpx.TransportError)  # technical ones, that may be over soon
_again: ContextVar[bool] = ContextVar("another_attempt_follows", default=False)


@dataclass
class AgentDeps:
    """What an agent and its subagents share during one run."""

    run: RunContext
    report: Callable[[RunEvent], None]
    output_tools: frozenset[str] = (
        frozenset()
    )  # the call that delivers a structured answer is not shown as a tool
    revisions: dict[str, int] = field(default_factory=dict)
    used: dict[str, int] = field(default_factory=dict)  # by the run so far, inside a workflow
    checked: dict[str, Any] | None = None  # what the guards know, there as well

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> core_schema.CoreSchema:
        """For Temporal, which carries these to the process that executes a tool. What is alive is found again there."""
        return core_schema.no_info_plain_validator_function(
            lambda value: value if isinstance(value, cls) else rebuild_deps.get()(value),
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda d: {
                    "output_tools": sorted(d.output_tools),
                    "revisions": d.revisions,
                    "used": d.used,
                    "checked": d.checked,
                    "exposed": d.run.exposure.seen,
                }
            ),
        )


rebuild_deps: ContextVar[Callable[[dict[str, Any]], AgentDeps]] = ContextVar("rebuild_deps")
AgentDeps.__pydantic_serializer__ = TypeAdapter(AgentDeps).serializer  # type: ignore[attr-defined]


Context = AgentContext[AgentDeps]
ToolLike = Callable[..., Awaitable[str]] | Tool[Any]


@dataclass
class RegisteredTool:
    tool: Tool[AgentDeps]
    writes: bool = False
    source: str = ""  # such as mcp:github
    uses: tuple[str, ...] = ()  # the tools that a graph flow calls
    diagram: str = ""  # of a graph flow, in Mermaid
    runner: Any = None  # of a graph flow, see flows/base.py
    operation: str = ""  # what it does, if several tools do the same
    target: Target | None = None


@dataclass(frozen=True)
class Toolbox:
    """What the application lends to tools. Connections of your own go through `closing`, which ends them with the application."""

    settings: Settings
    actions: ActionService
    uow: UowFactory
    closing: Callable[[Any], Any]


async def retried(call: Callable[[], Awaitable[Any]], retries: int, backoff: Backoff) -> Any:
    """`tool_retries`. The model hears of a technical failure only after the last attempt."""
    for attempt in range(1, retries + 1):
        token = _again.set(True)
        try:
            return await call()
        except FAILURES as e:
            log.warning("a tool failed, trying again", extra={"attempt": attempt, "reason": type(e).__name__})
        finally:
            _again.reset(token)
        await asyncio.sleep(backoff.wait(attempt))
    return await call()


def _failed(e: Exception) -> str:
    if isinstance(e, AgentburstError):
        return tool_error(e)
    log.warning("a tool failed", exc_info=e)
    return tool_error(Unavailable(f"the tool did not answer ({type(e).__name__})"))


def for_the_step(e: Exception) -> bool:
    """A step of a flow has to tell these from a refusal, so they reach it as they are."""
    return isinstance(e, NeedsOperator) or (
        current_flow_call.get() is not None
        and isinstance(e, OutcomeUnknown | ActionUnresolved | ArgumentsChanged)
    )


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Registry(dict[str, RegisteredTool]):
    def __init__(self, given: dict[str, RegisteredTool] | None = None) -> None:
        super().__init__(given or {})
        self.instead: dict[str, list[str]] = {}
        """Tools that an agent gets in place of the one it names."""
        self.actions: ActionService | None = getattr(given, "actions", None)

    def named(self, names: list[str]) -> list[str]:
        """The tools behind the names in an agent. One that is switched off since the agent was saved is left out."""
        return list(dict.fromkeys(x for n in names for x in self.instead.get(n, [n]) if x in self))

    def reach(self, names: Iterable[str]) -> set[str]:
        """These tools and the ones they call themselves."""
        return {x for n in names for x in (n, *(self[n].uses if n in self else ()))}

    def acts(self, name: str) -> bool:
        """Whether a call can change something."""
        return any(self[n].writes for n in self.reach([name]) if n in self)

    def add(
        self, *, writes: bool = False, source: str = "", target: Target | None = None, operation: str = ""
    ) -> Callable[[ToolLike], ToolLike]:
        """`writes` means the tool changes something: with features.hitl on, the user approves each call.

        `target` names the arguments that say whom or what it is aimed at, or is a function that finds the lasting id behind
        them. While the result of a call is not known, no other one with the same target is sent. Never name what may differ
        from one attempt to the next, such as a text or an amount. Without `target` the whole tool waits. Tools that do the
        same thing in different ways share an `operation`.
        """

        def register(given: ToolLike) -> ToolLike:
            tool: Tool[Any] = given if isinstance(given, Tool) else Tool(_reported(given))
            if tool.name in self:
                raise RuntimeError(f"two tools are called '{tool.name}'")
            self[tool.name] = RegisteredTool(tool, writes, source, operation=operation, target=target)
            return given

        return register


def _reported(call: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    """Tell the model about expected failures instead of ending the run."""

    @wraps(call)
    async def reported(*args: Any, **kwargs: Any) -> str:
        try:
            return await call(*args, **kwargs)
        except (AgentburstError, *FAILURES) as e:
            if (_again.get() and isinstance(e, FAILURES)) or for_the_step(e):
                raise
            return _failed(e)

    return reported


def schema_tool(
    call: Callable[..., Awaitable[str]],
    name: str,
    description: str | None,
    schema: dict[str, Any],
    *,
    takes_ctx: bool = False,
) -> Tool[Any]:
    """A tool whose arguments are described by a JSON Schema instead of a signature."""
    return Tool.from_schema(_reported(call), name, description, schema, takes_ctx=takes_ctx)
