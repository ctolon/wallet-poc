"""Saves every step of an agent before the next one begins, and continues from there after a crash.

The harness decides when to save (`StepPersistence`) and how a waiting subagent is resumed (`SubAgents`). This
module gives both a place in Postgres.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, cast

from pydantic_ai import RunContext as AgentContext
from pydantic_ai.agent import AgentRunResult, ModelRequestNode, WrapperAgent
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.step_persistence import ContinuableSnapshot, InMemoryStepStore, StepPersistence
from pydantic_ai_harness.sub_agents import DelegatedTask

from wallet_assistant.agent_runtime.parallel import slot
from wallet_assistant.agent_runtime.state import StepStore


@dataclass(frozen=True)
class Place:
    """Which conversation the current step belongs to."""

    thread_id: str
    run_id: str
    scope: str = ""


current_place: ContextVar[Place] = ContextVar("current_place")
current_call: ContextVar[str] = ContextVar("current_call", default="")
"""The tool call being executed. For a subagent it is the call that started it."""


def dump(messages: Sequence[ModelMessage]) -> list[Any]:
    return ModelMessagesTypeAdapter.dump_python(list(messages), mode="json")


def restore(messages: list[Any]) -> list[ModelMessage]:
    return ModelMessagesTypeAdapter.validate_python(messages)


class _Snapshots(InMemoryStepStore):
    """Keeps snapshots only. Run events and the ledger of actions have tables of their own."""

    def __init__(self, store: StepStore) -> None:
        super().__init__()
        self._store = store

    async def save_snapshot(self, snapshot: ContinuableSnapshot) -> None:
        at = current_place.get()
        await self._store.save(at.thread_id, at.run_id, dump(snapshot.messages), scope=at.scope)

    async def _nothing(self, *_: Any, **__: Any) -> None: ...

    register_run = get_run = append_event = record_tool_effect = get_tool_effect = _nothing  # type: ignore[assignment]


class StepDone(Exception):
    """Ends the execution after a saved step, where `one_step` asks for it."""


one_step: ContextVar[bool] = ContextVar("one_step", default=False)


@dataclass
class SaveSteps(StepPersistence[Any]):
    async def after_node_run(self, ctx: AgentContext[Any], *, node: Any, result: Any) -> Any:
        result = await super().after_node_run(ctx, node=node, result=result)
        # Only here, where nothing is on its way any more. A subagent belongs to the step of the call that started it.
        if one_step.get() and not current_place.get().scope:
            called = isinstance(m := ctx.messages[-1], ModelResponse) and bool(
                m.tool_calls
            )  # not a text sent back by a rubric
            if called and (isinstance(node, ModelRequestNode) or isinstance(result, ModelRequestNode)):
                raise StepDone
        return result

    async def on_run_error(self, ctx: AgentContext[Any], *, error: BaseException) -> AgentRunResult[Any]:
        # The last step is already saved. Saving again here would mark a call that is still on its way as
        # interrupted, or overwrite the work of the worker that has taken the run over.
        raise error


def save_steps(store: StepStore) -> SaveSteps:
    return SaveSteps(store=_Snapshots(store), capture_frontier=True)


class PausedSubagents:
    """What a subagent knew when it asked for an approval.

    Kept until the run ends rather than removed when taken: a worker that dies right after the user's
    decision must be able to take it again.
    """

    def __init__(self, store: StepStore) -> None:
        self._store = store

    async def save(self, state_id: str, state: bytes) -> None:
        await self._store.save_state(current_place.get().thread_id, state_id, state.decode())

    async def take(self, state_id: str) -> bytes | None:
        found = await self._store.state(current_place.get().thread_id, state_id)
        return found.encode() if found is not None else None


class ResumableAgent(WrapperAgent[Any, Any]):
    """A subagent that goes on where it stopped.

    After a crash the main agent repeats its open `task` call. Starting the subagent afresh would let the model
    ask for the same operation a second time under a new call id, which the ledger could not recognise.
    """

    def __init__(self, wrapped: Any, store: StepStore) -> None:
        super().__init__(wrapped)
        self._store = store

    async def run(self, user_prompt: Any = None, **options: Any) -> Any:  # type: ignore[override]
        parent = current_place.get()
        place = Place(parent.thread_id, parent.run_id, f"{parent.scope}/{current_call.get()}")
        saved = await self._store.latest(place.thread_id, place.scope, place.run_id)
        if saved and len(saved.messages) > len(options.get("message_history") or []):
            user_prompt = None
            capabilities = [
                # The saved conversation already begins with the task, so there is none to deliver.
                DelegatedTask(None, task_authority=cast(Any, c.task_authority))
                if isinstance(c, DelegatedTask)
                else c
                for c in options.get("capabilities") or []
            ]
            earlier = restore(saved.messages)
            options |= {
                "message_history": earlier,
                "deferred_tool_results": None,
                "capabilities": capabilities,
                "usage": RunUsage(requests=sum(isinstance(m, ModelResponse) for m in earlier)),
            }
        token = current_place.set(place)
        try:
            async with slot():
                return await super().run(user_prompt, **options)
        finally:
            current_place.reset(token)


class ScriptedAgent(WrapperAgent[Any, Any]):
    """A subagent that a script starts. Nothing of it is saved: after a crash the whole script runs again."""

    def __init__(self, wrapped: Any, listen: Any) -> None:
        super().__init__(wrapped)
        self._listen = listen

    async def run(self, user_prompt: Any = None, **options: Any) -> Any:  # type: ignore[override]
        async with slot():
            return await super().run(user_prompt, **{**options, "event_stream_handler": self._listen})
