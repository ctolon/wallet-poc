"""Graph flows: steps in an order that code decides, built with pydantic-graph.

A flow is a tool, so approvals, the ledger, cancelling and the audit log work for it as for any other. An agent with
`flow` calls it without asking a model. pydantic-graph keeps nothing between steps; this module saves them, see `flows.save`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import BaseModel, TypeAdapter
from pydantic_ai import Agent, Tool
from pydantic_ai.exceptions import ApprovalRequired, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelRequest, TextContent, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_graph import BaseNode, EndMarker, Graph, GraphBuilder, StepContext

from wallet_assistant.agent_runtime.approvals import Approvals
from wallet_assistant.agent_runtime.state import StepStore
from wallet_assistant.agent_runtime.steps import current_place
from wallet_assistant.agent_runtime.tools.base import Context, Registry, to_json
from wallet_assistant.application.ports import RunContext, RunEvent
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.models import args_hash, new_id

log = logging.getLogger(__name__)

FLOW = "flow"  # the source of a tool that is a flow
NOT_WITH_FLOW = ("tools", "subagents", "general_purpose_subagent", "response_schema", "rubric", "routes")
NO_QUESTIONS = "This needs the approval of the user, so it works only in a conversation."


@dataclass(frozen=True)
class Asking:
    """The model that `Steps.ask` uses: the one of the agent, with its limits, masking and guardrails."""

    model: Any
    instructions: str
    most: int


current_asking: ContextVar[Asking | None] = ContextVar("current_asking", default=None)


class StepFailed(Exception):
    """A tool refused or failed. A step may catch it; else the flow ends, and this text is its result."""


class Rejected(StepFailed):
    """The user did not approve the call."""


def _read(text: str) -> Any:
    """The result of a tool as a value. An error becomes an exception."""
    try:
        found = json.loads(text)
    except ValueError:
        return text
    if isinstance(found, dict) and found.keys() == {"error", "message"}:
        raise StepFailed(found["message"])
    return found


class _Pause(Exception):
    def __init__(self, call: str, metadata: dict[str, Any]) -> None:
        super().__init__(call)
        self.call, self.metadata = call, metadata


@dataclass
class Steps:
    """What a step may use, as `ctx.deps`."""

    request: str
    """What the user wrote, or what the agent passed on."""
    run: RunContext
    _ctx: Context
    _tools: Registry
    _approvals: Approvals
    _uses: tuple[str, ...]
    _said: dict[str, Any] = field(default_factory=dict)
    _at: int = 0  # which step
    _calls: int = 0  # in this step
    _asked: int = 0  # questions to the model
    _thought: dict[str, Any] = field(default_factory=dict)  # what it answered
    _again: dict[str, int] = field(default_factory=dict)  # how often the same was asked

    async def call(self, tool: str, **args: Any) -> Any:
        """Calls a tool as an agent would: the user is asked first where the settings say so, and what it does is on the ledger.

        If the user is asked, the flow stops here. The step then runs again from its beginning, so a step should
        have one such call, and nothing before it that may not happen twice.
        """
        if tool not in self._uses:
            raise RuntimeError(f"'{tool}' is not in `uses` of this flow")
        call, self._calls = f"{self._ctx.tool_call_id}.{self._at}.{self._calls}", self._calls + 1
        digest, metadata = args_hash(tool, args), None
        said = self._said.get(call)
        said = said if said and said["digest"] == digest else None  # other arguments are another question
        if said and said.get(
            "pause"
        ):  # approved before, then the tool itself had a question, see tools/mcp.py
            metadata = {"pause": said["pause"], "said": said["said"]}
        elif self._approvals.asks(tool, args, self.run.approvals, exposed=self.run.exposure.seen):
            if not said:
                raise _Pause(call, {"flow": {"call": call, "digest": digest, "tool": tool, "args": args}})
            decision = said["said"][0]
            if decision["type"] == "reject":
                raise Rejected(decision["message"])
            if decision["type"] == "answer":
                return decision["message"]
        report = self._ctx.deps.report
        report(RunEvent("tool.started", {"tool": tool, "call_id": call, "source": "subagent"}))
        if self._approvals.exposes(tool):
            await self.run.exposure.note()
        schema, status = self._tools[tool].tool.function_schema, "error"
        ctx = replace(
            self._ctx, tool_call_id=call, tool_name=tool, tool_call_approved=True, tool_call_metadata=metadata
        )
        try:
            found = _read(str(await schema.call(schema.validator.validate_python(args), ctx)))
            status = "success"
        except ApprovalRequired as e:
            raise _Pause(call, {**(e.metadata or {}), "flow": {"call": call, "digest": digest}}) from None
        finally:
            report(
                RunEvent(
                    "tool.completed", {"tool": tool, "call_id": call, "status": status, "source": "subagent"}
                )
            )
        return found

    async def ask[T: BaseModel](
        self,
        prompt: str,
        answer: type[T] | None = None,
        instructions: str | None = None,
        tools: Sequence[str] = (),
    ) -> Any:
        """Asks the model of the agent. With `answer`, the result is an object of that class.

        With `tools`, the model works as an agent inside this step: it calls them as often as it needs, then answers.
        They have to be in `uses`, and none may need an approval, because a step that waits begins again.

        When the flow begins again after a question to the user, the model is not asked again: what they approved stays as it was.
        """
        about = args_hash(
            "ask",
            {
                "prompt": prompt,
                "instructions": instructions,
                "answer": answer and answer.__name__,
                "tools": list(tools),
            },
        )
        n = self._again[about] = self._again.get(about, 0) + 1
        if (key := f"{about}.{n}") in (earlier := self._thought):
            return answer.model_validate(earlier[key]) if answer else earlier[key]
        found = await self._think(prompt, answer, instructions, tools)
        self._thought[key] = found.model_dump(mode="json") if isinstance(found, BaseModel) else found
        return found

    async def _think(
        self, prompt: str, answer: type[BaseModel] | None, instructions: str | None, tools: Sequence[str]
    ) -> Any:
        asking = current_asking.get()
        if asking is None:
            raise RuntimeError("no run is under way")
        self._asked += 1
        if self._asked > asking.most:
            raise StepFailed("The flow asked the model too often.")
        output: Any = answer or str
        lent = [self._as_tool(name) for name in self._lent(tools)]
        agent = Agent(
            asking.model,
            output_type=output,
            instructions=instructions or asking.instructions or None,
            retries=2,
            tools=lent,
        )
        most = asking.most - self._asked + 1 if tools else 3
        u = RunUsage()
        try:
            result = await agent.run(prompt, usage=u, usage_limits=UsageLimits(request_limit=most))
        except UsageLimitExceeded:
            raise StepFailed("The flow asked the model too often.") from None
        finally:  # what was used counts, also without an answer
            self._asked += max(u.requests - 1, 0)
            self._ctx.deps.report(
                RunEvent(
                    "usage",
                    {
                        "input_tokens": u.input_tokens,
                        "output_tokens": u.output_tokens,
                        "model_calls": u.requests,
                    },
                )
            )
        return result.output

    def _lent(self, tools: Sequence[str]) -> Sequence[str]:
        """The tools for a step that works as an agent."""
        for name in tools:
            if name not in self._uses:
                raise RuntimeError(f"'{name}' is not in `uses` of this flow")
            if self._approvals.asks(name, None, self.run.approvals, exposed=self.run.exposure.seen):
                raise RuntimeError(f"'{name}' may need an approval, so a step has to call it itself")
        return tools

    async def _lend(self, name: str, args: dict[str, Any]) -> str:
        try:
            found = await self.call(name, **args)
        except StepFailed as e:
            return to_json({"error": "failed", "message": str(e)})
        return found if isinstance(found, str) else to_json(found)

    def _as_tool(self, name: str) -> Tool[Any]:
        async def call(**args: Any) -> str:
            return await self._lend(name, args)

        about = self._tools[name].tool.tool_def
        return Tool.from_schema(call, name, about.description, about.parameters_json_schema)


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


def _either(steps: Sequence[Any]) -> Any:
    union: Any = steps[0]
    for step in steps[1:]:
        union |= step
    return union


class Flows(dict[str, Flow]):
    def add(self, flow: Flow) -> None:
        if flow.name in self:
            raise RuntimeError(f"two flows are called '{flow.name}'")
        self[flow.name] = flow

    def join(self, tools: Registry, settings: Settings, store: StepStore, approvals: Approvals) -> None:
        """Offer them as tools. A flow whose tools are not all switched on is left out."""
        for flow in self.values():
            if missing := [x for x in flow.uses if x not in tools]:
                log.warning(
                    "a flow is left out, because tools it uses are off",
                    extra={"flow": flow.name, "missing": missing},
                )
                continue
            graph = flow.graph()
            runner = _Runner(flow, graph, tools, store, approvals, settings.flows.of(flow.name) == "steps")
            tools.add(source=FLOW)(runner.tool())
            tools[flow.name] = replace(tools[flow.name], uses=flow.uses, diagram=graph.render())


class _Runner:
    def __init__(
        self, flow: Flow, graph: Any, tools: Registry, store: StepStore, approvals: Approvals, saves: bool
    ) -> None:
        self._flow, self._graph, self._tools, self._store, self._approvals, self._saves = (
            flow,
            graph,
            tools,
            store,
            approvals,
            saves,
        )
        self._state = TypeAdapter(flow.state)
        self._nodes = {x.get_node_id(): (x, TypeAdapter(x)) for x in flow.steps}

    def tool(self) -> Any:
        async def flow(ctx: Context, request: str) -> str:
            return await self._run(ctx, request)

        return Tool(flow, name=self._flow.name, description=self._flow.description)

    async def _run(self, ctx: Context, request: str) -> str:
        place, key = current_place.get(), f"flow/{ctx.deps.run.run_id}/{ctx.tool_call_id}"
        kept = json.loads(await self._store.state(place.thread_id, key) or "{}")
        said = kept.setdefault("said", {})
        given = ctx.tool_call_metadata or {}
        if "said" in given:
            about = given["flow"]
            said[about["call"]] = {
                "digest": about["digest"],
                "said": given["said"],
                "pause": given.get("pause"),
            }
        steps = Steps(request, ctx.deps.run, ctx, self._tools, self._approvals, self._flow.uses, said)
        steps._thought = kept.setdefault("thought", {})
        state, node = self._flow.state(), self._flow.start()
        if self._saves and "node" in kept:
            state, node = (
                self._state.validate_python(kept["state"]),
                self._nodes[kept["node"]][1].validate_python(kept["values"]),
            )
            steps._at, steps._asked = kept["at"], kept["asked"]

        async def save() -> None:
            await self._store.save_state(place.thread_id, key, json.dumps(kept))

        if "said" in given:
            await save()  # a process that takes over does not get the decision again
        try:
            async with self._graph.iter(state=state, deps=steps, inputs=node) as run:
                async for following in run:
                    if isinstance(following, EndMarker):
                        return str(following.value)
                    for task in following:
                        if not isinstance(task.inputs, BaseNode) or task.node_id not in self._nodes:
                            continue  # `begin`, and the branches between steps
                        if task.inputs is not node:
                            node, steps._at, steps._calls = task.inputs, steps._at + 1, 0
                        self._told(ctx, steps._at, task.node_id)
                        if self._saves:
                            kept |= {
                                "node": task.node_id, "values": self._nodes[task.node_id][1].dump_python(node, mode="json"),
                                "state": self._state.dump_python(state, mode="json"), "at": steps._at, "asked": steps._asked,
                            }  # fmt: skip
                            await save()
        except _Pause as p:
            kept["pauses"] = kept.get("pauses", 0) + 1
            await save()
            p.metadata["flow"]["n"] = kept["pauses"]
            raise ApprovalRequired(metadata=p.metadata) from None
        except StepFailed as e:
            return str(e)
        raise RuntimeError(f"the flow '{self._flow.name}' ended without a result")

    def _told(self, ctx: Context, at: int, step: str) -> None:
        ctx.deps.report(
            RunEvent(
                "tool.progress",
                {
                    "tool": self._flow.name,
                    "call_id": ctx.tool_call_id,
                    "progress": at + 1,
                    "total": None,
                    "message": step,
                },
            )
        )


class FlowModel(FunctionModel):
    """Stands where the model of an agent stands: calls the flow with the message of the user, and says what it returned."""

    def __init__(self, flow: str) -> None:
        self._flow = flow
        super().__init__(stream_function=self._next, model_name=FLOW)

    async def _next(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart) and part.tool_name == self._flow:
                yield part.model_response_str(wrap_if_error=False)
                return
        if self._flow not in {t.name for t in info.function_tools}:
            yield NO_QUESTIONS
            return
        yield {
            0: DeltaToolCall(
                self._flow, json.dumps({"request": _request(messages)}), tool_call_id=f"call_{new_id()}"
            )
        }


def _request(messages: list[ModelMessage]) -> str:
    """The last message of the user, not what the harness adds."""
    for m in reversed(messages):
        for p in reversed(m.parts) if isinstance(m, ModelRequest) else ():
            items = p.content if isinstance(p, UserPromptPart) and not isinstance(p.content, str) else ()
            if texts := [
                x.content for x in items if isinstance(x, TextContent) and (x.metadata or {}).get("run_id")
            ]:
                return texts[-1]
    return ""
