"""Where flows meet Pydantic AI: how a step calls a tool and asks the model, and how an agent calls a flow."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, Tool
from pydantic_ai.exceptions import ApprovalRequired, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelRequest, TextContent, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.usage import RunUsage, UsageLimits

from wallet_assistant.agent_runtime.flows.base import FLOW, NO_QUESTIONS, BaseSteps, Kept, Runner, StepFailed
from wallet_assistant.agent_runtime.tools.base import Context
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.domain.models import new_id


@dataclass(frozen=True)
class Asking:
    """The model that `Steps.ask` uses: the one of the agent, with its limits, masking and guardrails."""

    model: Any
    instructions: str
    most: int


current_asking: ContextVar[Asking | None] = ContextVar("current_asking", default=None)


class Steps(BaseSteps):
    def __init__(self, ctx: Context, *args: Any) -> None:
        super().__init__(*args)
        self._ctx = ctx

    def _report(self, kind: str, data: dict[str, Any]) -> None:
        self._ctx.deps.report(RunEvent(kind, data))

    async def _invoke(
        self, tool: str, args: dict[str, Any], call: str, digest: str, said: dict[str, Any] | None
    ) -> str:
        schema = self._flow.tools[tool].tool.function_schema
        answered = (
            {"pause": said["pause"], "said": said["said"]} if said and said.get("pause") else None
        )  # see tools/mcp.py
        ctx = replace(
            self._ctx, tool_call_id=call, tool_name=tool, tool_call_approved=True, tool_call_metadata=answered
        )
        try:
            return str(await schema.call(schema.validator.validate_python(args), ctx))
        except ApprovalRequired as e:
            asked = {"call": call, "digest": digest, "pause": (e.metadata or {})["pause"]}
        self._pause(asked)
        raise RuntimeError("the flow should have stopped here")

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
            self._report(
                "usage",
                {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "model_calls": u.requests},
            )
        return result.output

    def _as_tool(self, name: str) -> Tool[Any]:
        async def call(**args: Any) -> str:
            return await self._lend(name, args)

        about = self._flow.tools[name].tool.tool_def
        return Tool.from_schema(call, name, about.description, about.parameters_json_schema)


def flow_tool(runner: Runner) -> Tool[Any]:
    """The flow as a tool of an agent."""

    async def flow(ctx: Context, request: str) -> str:
        def steps(kind: type[Steps], kept: Kept, runner: Runner, place: Callable[[], str]) -> Steps:
            return kind(ctx, request, ctx.deps.run, kept, runner, place)

        def pause(waiting: dict[str, Any]) -> list[dict[str, str]]:
            given = ctx.tool_call_metadata or {}  # see `_results` in runtime.py
            if "said" in given and given["flow"]["n"] == waiting["n"]:
                return given["said"]
            raise ApprovalRequired(metadata={"flow": waiting})

        return await runner.run(ctx.deps.run, ctx.tool_call_id or "", request, steps, pause)

    return Tool(flow, name=runner.name, description=runner.description)


class FlowModel(FunctionModel):
    """Stands where the model of an agent stands: calls the flow with the message of the user, and says what it returned."""

    def __init__(self, flow: str) -> None:
        self._flow = flow
        super().__init__(stream_function=self._next, model_name=FLOW)

    async def _next(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        for part in (
            () if _asked(messages[-1]) else messages[-1].parts
        ):  # beside a new message, it is the result of an earlier call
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
    return next((text for m in reversed(messages) if (text := _asked(m)) is not None), "")


def _asked(m: ModelMessage) -> str | None:
    for p in reversed(m.parts) if isinstance(m, ModelRequest) else ():
        items = p.content if isinstance(p, UserPromptPart) and not isinstance(p.content, str) else ()
        if texts := [
            x.content for x in items if isinstance(x, TextContent) and (x.metadata or {}).get("run_id")
        ]:
            return texts[-1]
    return None
