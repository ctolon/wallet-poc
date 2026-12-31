"""Flows written with LangGraph: a `StateGraph` whose steps are functions.

LangGraph saves the state after every step, under an id of its own for every flow. That is what `GET /v1/flows/{id}/history`
shows and what an operator may correct. Decisions of the user are not passed through LangGraph: they are saved with the flow,
where a step that runs again finds them.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, get_type_hints

from langchain_core.runnables.config import var_child_runnable_config
from langgraph.channels import LastValue
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_config
from langgraph.errors import InvalidUpdateError
from langgraph.graph import StateGraph
from langgraph.pregel import Pregel
from langgraph.types import interrupt
from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python

from wallet_assistant.agent_runtime.flows.base import BaseSteps, Kept, Parts, Paused, Runner, progress
from wallet_assistant.agent_runtime.flows.steps import Steps
from wallet_assistant.application.ports import RunContext
from wallet_assistant.domain.errors import Conflict, ValidationFailed
from wallet_assistant.domain.models import FlowRun

ENGINE = "langgraph"
_current: ContextVar[BaseSteps] = ContextVar("current_steps")


class GraphSteps(Steps):
    def _pause(self, ask: dict[str, Any]) -> None:
        interrupt(ask)


def steps() -> BaseSteps:
    """What a step may use: `call`, `ask`, `request` and `run`."""
    return _current.get()


@dataclass(frozen=True)
class Flow:
    name: str
    description: str
    """For the model that may call it."""
    graph: StateGraph[Any, Any, Any, Any]
    """Its state has `request`, what the user wrote or the agent passed on, and `answer`, the result."""
    uses: tuple[str, ...] = ()
    """The tools it calls."""
    editable: tuple[str, ...] = ()
    """Fields of the state that an operator may correct while the flow is held."""
    keeps: Literal["run", "conversation"] = "run"
    """With `conversation`, the next request in the same conversation finds the state as the last one left it."""

    def runner(self, parts: Parts) -> Runner:
        return GraphRunner(self, parts)


class GraphRunner(Runner):
    engine = ENGINE

    def __init__(self, flow: Flow, parts: Parts) -> None:
        super().__init__(flow, parts)
        self.keeps, self.editable, self._built = flow.keeps, flow.editable, flow.graph
        for name, node in flow.graph.nodes.items():
            if isinstance(node.runnable, Pregel):
                raise RuntimeError(
                    f"flow '{flow.name}': step '{name}' is a graph of its own; its calls would have no lasting ids. Write its steps into this graph"
                )
            if node.retry_policy:
                raise RuntimeError(
                    f"flow '{flow.name}': step '{name}' has a retry_policy; the run repeats what may be repeated"
                )
        self._types = get_type_hints(flow.graph.state_schema)
        for name in flow.editable:
            if type(flow.graph.channels.get(name)) is not LastValue:
                raise RuntimeError(
                    f"flow '{flow.name}': '{name}' cannot be editable, because the state has no such field or combines its values"
                )
        self._graph: Any = flow.graph.compile(checkpointer=parts.saver, name=flow.name)
        self.diagram = self._graph.get_graph().draw_mermaid()
        # Inside a workflow of Temporal the flow is one activity.
        self.saves = self.saves and (
            not parts.settings.runs_in_workflows or parts.settings.flows.experimental_temporal_workflow
        )

    @staticmethod
    def _at(flow: FlowRun) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": flow.id},
            "metadata": {"round": flow.data.get("round", "")},
            "recursion_limit": 250,
        }

    async def drive(self, kept: Kept, request: str, run: RunContext, steps: Callable[..., BaseSteps]) -> str:
        def place() -> str:
            about: dict[str, Any] = get_config().get("metadata", {})
            path: Any = about.get("langgraph_path") or ("",)
            branch = f".{path[1]}" if path[0] == "__pregel_push" else ""  # one of several that `Send` started
            return f"{about['langgraph_node']}.{about['langgraph_step'] - kept.flow.edits}{branch}"  # an edit counts as a step

        used = steps(GraphSteps, kept, self, place)
        outer = (
            var_child_runnable_config.get()
        )  # an agent built with LangGraph calls this one; it must not be taken for a part of that
        config, tokens = (
            self._at(kept.flow) | _tracing(outer),
            (_current.set(used), var_child_runnable_config.set(None)),
        )
        try:
            before, at = await self._graph.aget_state(config), 0
            begun = before.created_at is not None and before.metadata.get("round") == kept.data["round"]
            first = {"request": request, **({"answer": ""} if self.keeps == "conversation" else {})}
            async for part in self._graph.astream(
                None if begun else first,
                config,
                stream_mode="updates",
                context=run,
                durability="sync" if self.saves else "exit",
            ):
                for step in part:
                    if not step.startswith("__"):
                        at += 1
                        progress(used._report, self.name, kept.flow.call, at, step)
            after = await self._graph.aget_state(config)
        finally:
            var_child_runnable_config.reset(tokens[1])
            _current.reset(tokens[0])
        if asks := [i.value for t in after.tasks for i in t.interrupts]:
            if len(after.tasks) > 1 and not self.settings.flows.parallel_approvals:
                raise RuntimeError(
                    f"flow '{self.name}': a step that runs beside others asked for an approval, which needs flows.parallel_approvals"
                )
            raise Paused(asks)
        return str(after.values.get("answer") or "")

    # --- for operators ---

    async def state(self, flow: FlowRun) -> dict[str, Any]:
        return to_jsonable_python((await self._graph.aget_state(self._at(flow))).values, fallback=str)

    async def history(self, flow: FlowRun, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "at": s.created_at,
                "next": [x for x in s.next if not x.startswith("__")],
                "state": to_jsonable_python(s.values, fallback=str),
            }
            async for s in self._graph.aget_state_history(self._at(flow), limit=limit)
        ]

    async def edit(self, flow: FlowRun, values: dict[str, Any], dry: bool) -> None:
        if not values or (wrong := sorted(set(values) - set(self.editable))):
            raise ValidationFailed(
                "these fields cannot be changed" if values else "nothing to change",
                fields=wrong if values else [],
                editable=list(self.editable),
            )
        try:
            new = {k: TypeAdapter(self._types[k]).validate_python(v) for k, v in values.items()}
        except ValidationError as e:
            raise ValidationFailed(
                "a value does not fit",
                errors=e.errors(include_url=False, include_context=False, include_input=False),
            ) from None
        config = self._at(flow)
        now, before = (
            await self._graph.aget_state(config),
            [s async for s in self._graph.aget_state_history(config, limit=2)][1:],
        )
        if not now.next:
            raise Conflict("no step follows, so there is nothing to correct")
        # LangGraph records a change as if a step had made it, and then looks where that step leads. Only what leads to the
        # same steps is allowed, which a copy finds out first.
        for step in (None, *(before[0].next if before else ())):
            copy = await self._copy(config)
            try:
                await copy.aupdate_state(config, new, as_node=step)
            except InvalidUpdateError:
                continue
            if sorted((await copy.aget_state(config)).next) == sorted(now.next):
                if not dry:
                    await self._graph.aupdate_state(config, new, as_node=step)
                return
        raise Conflict("with these values other steps would follow, which a correction may not bring about")

    async def _copy(self, config: Any) -> Any:
        saver, copy = self._graph.checkpointer, InMemorySaver()
        copy.get_next_version = saver.get_next_version
        found = await saver.aget_tuple(config)
        await copy.aput(
            {"configurable": {**config["configurable"], "checkpoint_ns": ""}},
            found.checkpoint,
            found.metadata,
            found.checkpoint["channel_versions"],
        )
        return self._built.compile(checkpointer=copy)


def _tracing(outer: Any) -> dict[str, Any]:
    """Tracing goes on below the agent that called. What LangGraph uses to stream that agent's answer does not."""
    manager = (outer or {}).get("callbacks")
    if manager is None or isinstance(manager, list):
        return {"callbacks": manager} if manager else {}
    mine = manager.copy()
    for kind in ("handlers", "inheritable_handlers"):
        setattr(
            mine, kind, [h for h in getattr(mine, kind) if not type(h).__module__.startswith("langgraph.")]
        )
    return {"callbacks": mine}
