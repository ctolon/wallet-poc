"""The parts of an agent that differ when it thinks inside a Temporal workflow, see workflows.py.

`TemporalDurability` of Pydantic AI turns requests to the model and tools into activities. Here is what it leaves to us: agents
that are made while the worker runs, models that other parts of the agent ask, and subagents that wait for the user.
"""

from __future__ import annotations

import inspect
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic_ai import FunctionToolset, Tool
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin, TemporalDurability, TemporalRunContext
from pydantic_ai.durable_exec.temporal._payload_converter import type_adapter
from pydantic_ai.exceptions import (
    ApprovalRequired,
    ModelAPIError,
    ModelRetry,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import ModelResponse
from pydantic_ai.tools import DeferredToolRequests
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.sub_agents._deferred import deferral_metadata, resume_state
from pydantic_core import PydanticSerializationError
from temporalio import activity
from temporalio.api.common.v1 import Payload
from temporalio.common import RawValue
from temporalio.exceptions import ApplicationError

from wallet_assistant.agent_runtime.model import AsideModel
from wallet_assistant.agent_runtime.outside import current_reach, outside
from wallet_assistant.agent_runtime.steps import PausedSubagents
from wallet_assistant.agent_runtime.tools.base import Context
from wallet_assistant.agent_runtime.tools.builtin import summarised
from wallet_assistant.agent_runtime.workflows import Live, activity_options, current_prepared, workflow_id
from wallet_assistant.domain.errors import AgentburstError

__all__ = ["Live", "activity_options", "current_prepared", "workflow_id"]

PLUGINS = (PydanticAIPlugin(),)
UNSUPPORTED = ("writes_capabilities", "writes_answer_formats", "background_tools", "stale_files")
"""Fields of an agent that need the process in which the run began."""


def in_thread[T](make: Callable[[], T]) -> T:
    """Workflow code may not make clients and locks; a thread of its own is outside of the workflow."""
    made, failed = list[T](), list[BaseException]()

    def work() -> None:
        try:
            made.append(make())
        except BaseException as e:
            failed.append(e)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    if failed:
        raise failed[0]
    return made[0]


class AsideOutside(AsideModel):
    """Such a model is asked in an activity. The workflow counts what it used."""

    async def _asked(self, *args: Any, **kwargs: Any) -> ModelResponse:
        ask = super()._asked
        try:
            return await outside(f"model: {self.model_name}", ModelResponse, lambda: ask(*args, **kwargs))
        except (AgentburstError, ModelAPIError):
            raise
        except Exception as e:  # these parts know what to do when a model fails
            raise ModelAPIError(self.model_name, str(e)) from e


class RunView(TemporalRunContext[Any]):
    """What a tool sees of the run in an activity. The messages would be sent, and kept, once for every call."""

    @classmethod
    def serialize_run_context(cls, ctx: Any) -> dict[str, Any]:
        return {**super().serialize_run_context(ctx), "summarised": summarised(ctx)}


def durability(options: Any, listen: Any, models: Mapping[str, Any]) -> TemporalDurability[Any]:
    return TemporalDurability(
        run_context_type=RunView,
        activity_config=options,
        event_stream_handler=listen,
        models=models or None,  # type: ignore[arg-type]
    )


class Delegation(AbstractCapability[Any]):
    """`task` as code of the workflow, so that Temporal shows what a subagent does and the user can be asked in the middle."""

    def __init__(self, name: str, agents: Sequence[tuple[str, Any]], store: Any, limits: UsageLimits) -> None:
        self.id = "delegation"
        self.agents = {str(a.name): a for _, a in agents}
        self._about = {str(a.name): about for about, a in agents}
        self._store, self._limits, self._name = store, limits, name
        self._tools = self._toolset()  # held: Temporal knows a set of tools by its functions

    def get_instructions(self) -> str:
        known = "\n".join(f"- {name}: {about}" for name, about in self._about.items())
        return f"Give work to a sub-agent with `{self._name}`. A sub-agent does not see this conversation. The sub-agents:\n{known}"

    def get_toolset(self) -> Any:
        return self._tools

    def _toolset(self) -> Any:
        async def task(ctx: Context, agent_name: str, task: str) -> str:
            """Delegate a self-contained task to a named sub-agent and return its result.

            Args:
                ctx: The run.
                agent_name: Name of the sub-agent. Must be one of the agents listed in the instructions.
                task: The complete, self-contained instruction for the sub-agent.
            """
            return await self._delegate(ctx, agent_name, task)

        tool = Tool(task, name=self._name, takes_ctx=True, metadata={"temporal": False})
        return FunctionToolset([tool], id="delegation")

    async def _delegate(self, ctx: Context, name: str, task: str) -> str:
        if name not in self.agents:
            raise ModelRetry(f"Unknown sub-agent {name!r}. The sub-agents: {', '.join(self.agents)}")
        about: dict[str, Any] = {"agent_name": name, "task": task, "tool_call_id": ctx.tool_call_id}
        paused, options = PausedSubagents(self._store), dict[str, Any]()
        if ctx.tool_call_approved and (back := await resume_state(paused, ctx.tool_call_metadata, **about)):
            options = {"message_history": back.messages, "deferred_tool_results": back.results}
        try:
            result = await self.agents[name].run(
                None if options else task, deps=ctx.deps, usage_limits=self._limits, **options
            )
        except (UsageLimitExceeded, UnexpectedModelBehavior) as e:
            raise ModelRetry(f"Sub-agent {name!r} failed: {e}") from e
        if not isinstance(asked := result.output, DeferredToolRequests):
            return str(asked)
        messages = result.all_messages()
        raise ApprovalRequired(
            metadata=await outside(
                "subagent waits",
                dict[str, Any],
                lambda: deferral_metadata(paused, requests=asked, messages=messages, **about),
            )
        )


def activities_of(agents: Sequence[Any]) -> dict[str, Any]:
    """By name. Temporal wants to know them when a worker starts, but agents are made later."""
    found: dict[str, Any] = {}
    for agent in agents:
        if durable := TemporalDurability.from_agent(agent):
            for f in durable.temporal_activities:
                known = activity._Definition.must_from_callable(f)
                found[str(known.name)] = (f, known.arg_types or [], known.ret_type)
    return found


async def call_activity(found: dict[str, Any], name: str, args: Sequence[RawValue]) -> Any:
    if name not in found:
        raise ApplicationError(f"this version of the agent has no '{name}'", type="NondeterminismError")
    f, types, kind = found[name]
    read, write = activity.payload_converter().from_payload, activity.payload_converter().to_payload
    current_reach.set(None)
    done = f(*(read(a.payload, t) for a, t in zip(args, types, strict=False)))
    result = await done if inspect.isawaitable(done) else done
    try:
        return RawValue(write(result))
    except (
        PydanticSerializationError
    ):  # a value inside that only its type knows how to write, such as a verdict of a guard
        text = type_adapter(kind).dump_json(result, by_alias=True)
        return RawValue(Payload(metadata={"encoding": b"json/plain"}, data=text))
