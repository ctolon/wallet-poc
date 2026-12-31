"""Flows written with pydantic-graph: every step is a class, and what it returns is the next step.

pydantic-graph keeps nothing between steps, so the newest step and the state are saved with the flow, see `flows.save`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter
from pydantic_graph import BaseNode, EndMarker, Graph, GraphBuilder, StepContext

from wallet_assistant.agent_runtime.flows.base import BaseSteps, Kept, Parts, Runner, progress
from wallet_assistant.agent_runtime.flows.steps import Steps
from wallet_assistant.application.ports import RunContext
from wallet_assistant.domain.models import FlowRun

ENGINE = "pydantic_graph"


@dataclass(frozen=True)
class Flow:
    name: str
    description: str
    """For the model that may call it."""
    start: type[BaseNode[Any, Steps, str]]
    """The first step. It takes no arguments."""
    steps: Sequence[type[BaseNode[Any, Steps, str]]]
    """All of them: only these can be saved."""
    state: type[Any]
    """A dataclass or Pydantic model whose fields have defaults."""
    uses: tuple[str, ...] = ()
    """The tools it calls."""

    def graph(self) -> Graph[Any, Steps, Any, str]:
        g = GraphBuilder(
            name=self.name, state_type=self.state, deps_type=Steps, input_type=BaseNode, output_type=str
        )

        @g.step(node_id="begin")
        async def begin(ctx: StepContext[Any, Steps, Any]) -> Any:
            return ctx.inputs

        # Where it goes on is only known then, so every step can follow the first one.
        begin.call.__annotations__["return"] = _either(self.steps)
        for step in self.steps:
            g.add(g.node(step))
        g.add(g.edge_from(g.start_node).to(begin))
        return g.build()

    def runner(self, parts: Parts) -> Runner:
        return NodeRunner(self, parts)


def _either(steps: Sequence[Any]) -> Any:
    union: Any = steps[0]
    for step in steps[1:]:
        union |= step
    return union


class NodeRunner(Runner):
    engine = ENGINE

    def __init__(self, flow: Flow, parts: Parts) -> None:
        super().__init__(flow, parts)
        self._flow, self._graph = flow, flow.graph()
        self.diagram = self._graph.render()
        self._state = TypeAdapter(flow.state)
        self._nodes = {x.get_node_id(): (x, TypeAdapter(x)) for x in flow.steps}

    async def drive(self, kept: Kept, request: str, run: RunContext, steps: Callable[..., BaseSteps]) -> str:
        data, at, name = kept.data, 0, self._flow.start.get_node_id()
        used: Any = steps(Steps, kept, self, lambda: f"{name}.{at}")
        state, node = self._flow.state(), self._flow.start()
        if self.saves and "node" in data:
            name, at, used._asked = data["node"], data["at"], data["asked"]
            state, node = (
                self._state.validate_python(data["state"]),
                self._nodes[name][1].validate_python(data["values"]),
            )
        async with self._graph.iter(state=state, deps=used, inputs=node) as going:
            async for following in going:
                if isinstance(following, EndMarker):
                    return str(following.value)
                for task in following:
                    if not isinstance(task.inputs, BaseNode) or task.node_id not in self._nodes:
                        continue  # `begin`, and the branches between steps
                    if task.inputs is not node:
                        node, at = task.inputs, at + 1
                    name = task.node_id
                    progress(used._report, self.name, kept.flow.call, at + 1, name)
                    if self.saves:
                        data |= {
                            "node": name, "values": self._nodes[name][1].dump_python(node, mode="json"),
                            "state": self._state.dump_python(state, mode="json"), "at": at, "asked": used._asked,
                        }  # fmt: skip
                        await kept.save()
        raise RuntimeError(f"the flow '{self.name}' ended without a result")

    async def state(self, flow: FlowRun) -> dict[str, Any]:
        return flow.data.get("state") or {}

    async def history(self, flow: FlowRun, limit: int) -> list[dict[str, Any]]:
        """Only the newest step is kept."""
        return (
            [{"at": flow.updated_at, "next": [flow.data["node"]], "state": flow.data.get("state") or {}}]
            if "node" in flow.data
            else []
        )
