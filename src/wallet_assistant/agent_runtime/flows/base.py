"""What graph flows have in common, whichever engine runs them.

A flow is a tool, so approvals, the ledger, cancelling and the audit log work for it as for any other. What has to outlive the
process is in the table `flows`: what the model answered, what the user decided and what an operator settled. A step that runs
again finds all of it, and every call keeps its id, so nothing is asked or sent twice.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from wallet_assistant.agent_runtime.approvals import Approvals
from wallet_assistant.agent_runtime.outside import outside
from wallet_assistant.agent_runtime.tools.base import Registry, to_json
from wallet_assistant.application.actions import ActionService, FlowCall, current_flow_call
from wallet_assistant.application.flows import FlowRecords
from wallet_assistant.application.ports import RunContext
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.errors import (
    ActionUnresolved,
    ArgumentsChanged,
    Conflict,
    NeedsOperator,
    OutcomeUnknown,
)
from wallet_assistant.domain.models import ASK_USER, FlowRun, args_hash

log = logging.getLogger(__name__)

FLOW = "flow"  # the source of a tool that is a flow
NOT_WITH_FLOW = ("tools", "subagents", "general_purpose_subagent", "response_schema", "rubric", "routes")
NO_QUESTIONS = "This needs the approval of the user, so it works only in a conversation."
HELD = {
    "outcome_unknown": "Another system did not confirm an operation, which may have been applied. This stopped there, so that it is not repeated.",
    "arguments_changed": "A step was repeated and asked for something else than the first time. This stopped there, and nothing more was sent.",
    "action_unresolved": "An earlier operation with the same target has no confirmed result. This stopped there, and nothing more was sent.",
}
OPERATOR = " An operator has to look at it. The conversation can go on in the meantime."


class StepFailed(Exception):
    """A tool refused or failed. A step may catch it; else the flow ends, and this text is its result.

    An operation whose result is not known is not a failure: it raises `OutcomeUnknown`, which is another class on purpose.
    """


class Rejected(StepFailed):
    """The user did not approve the call."""


class Paused(Exception):
    """The flow has to wait for the user. Each entry of `asks` is a call to approve, or what a tool wants to know."""

    def __init__(self, asks: list[dict[str, Any]]) -> None:
        super().__init__("waits for the user")
        self.asks = asks


def shown(waiting: dict[str, Any]) -> list[tuple[int, str, dict[str, Any]]]:
    """What the user sees of a pause: position, tool and arguments. A flow may ask several times under one call."""
    actions: list[tuple[str, dict[str, Any]]] = []
    for ask in waiting["asks"]:
        actions += (
            [(ASK_USER, args) for args in ask["pause"]["shown"]]
            if "pause" in ask
            else [(ask["tool"], ask["args"])]
        )
    return [(waiting["n"] * 10_000 + i, tool, args) for i, (tool, args) in enumerate(actions)]


def read(text: str) -> Any:
    """The result of a tool as a value. An error becomes an exception."""
    try:
        found = json.loads(text)
    except ValueError:
        return text
    if isinstance(found, dict) and found.keys() == {"error", "message"}:
        raise StepFailed(found["message"])
    return found


class Kept:
    """What is saved of a flow."""

    def __init__(self, flow: FlowRun, records: FlowRecords) -> None:
        self.flow, self.data, self._records, self._saving = flow, flow.data, records, asyncio.Lock()

    async def save(self, status: str | None = None, reason: str | None = None) -> None:
        async with self._saving:  # branches that work at the same time save all of it, one after the other
            await self._records.save(self.flow.id, self.data, status, reason)


@dataclass
class BaseSteps:
    """What a step may use."""

    request: str
    """What the user wrote, or what the agent passed on."""
    run: RunContext
    _kept: Kept
    _flow: Runner
    _place: Callable[[], str]
    """Which step this is, and for which time: the same after a restart."""
    _calls: dict[str, int] = field(default_factory=dict)  # by place
    _asked: int = 0  # questions to the model
    _again: dict[str, int] = field(default_factory=dict)  # how often the same was asked

    async def call(self, tool: str, **args: Any) -> Any:
        """Calls a tool as an agent would: the user is asked first where the settings say so, and what it does is on the ledger.

        If the user is asked, the flow stops here. The step then runs again from its beginning, so nothing before the call
        may be something that must not happen twice; other calls of this kind may, because they are on the ledger.

        Raises `StepFailed` if it was refused, and `OutcomeUnknown` if nobody knows. Leave the second one alone: the flow
        then waits for an operator.
        """
        if tool not in self._flow.uses:
            raise RuntimeError(f"'{tool}' is not in `uses` of this flow")
        place, data = self._place(), self._kept.data
        n = self._calls[place] = self._calls.get(place, 0) + 1
        call, digest = f"{self._kept.flow.id}.{place}.{n}", args_hash(tool, args)
        said = data.get("said", {}).get(call)
        said = said if said and said["digest"] == digest else None  # other arguments are another question
        changed = "ask_user" if data.get("edited") else self._flow.settings.flows.changed_arguments
        token = current_flow_call.set(
            FlowCall(self._kept.flow.id, call, changed, call in data.get("accepted", ()))
        )
        try:
            return await self._call(tool, args, call, digest, said)
        except ArgumentsChanged:
            data.setdefault("changed", {})[call] = {"tool": tool}
            await self._kept.save()
            raise
        finally:
            current_flow_call.reset(token)

    async def _call(
        self, tool: str, args: dict[str, Any], call: str, digest: str, said: dict[str, Any] | None
    ) -> Any:
        flow = self._flow
        first = await flow.actions.look(self.run, tool, args) if flow.tools[tool].writes else ""
        if said and said.get("pause"):
            pass  # approved before, then the tool itself had a question
        elif first != "known" and (
            first == "ask"
            or flow.approvals.asks(tool, args, self.run.approvals, exposed=self.run.exposure.seen)
        ):
            if not said:
                self._pause({"call": call, "digest": digest, "tool": tool, "args": args})
                raise RuntimeError("the flow should have stopped here")
            decision = said["said"][0]
            if decision["type"] == "reject":
                raise Rejected(decision["message"])
            if decision["type"] == "answer":
                return decision["message"]
        self._report("tool.started", {"tool": tool, "call_id": call, "source": "subagent"})
        if flow.approvals.exposes(tool):
            await self.run.exposure.note()
        status = "error"
        try:
            found = read(await self._invoke(tool, args, call, digest, said))
            status = "success"
        finally:
            self._report(
                "tool.completed", {"tool": tool, "call_id": call, "status": status, "source": "subagent"}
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

        The answer is saved before this returns. A step that runs again gets the same one, so what the user approved stays as it was.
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
        same = f"{self._place()}.{about[:16]}"
        n = self._again[same] = self._again.get(same, 0) + 1
        key, thought = f"{same}.{n}", self._kept.data.setdefault("thought", {})
        if key not in thought:
            found = await self._think(prompt, answer, instructions, tools)
            thought[key] = found.model_dump(mode="json") if isinstance(found, BaseModel) else found
            await self._kept.save()
        return answer.model_validate(thought[key]) if answer else thought[key]

    def _lent(self, tools: Sequence[str]) -> Sequence[str]:
        """The tools for a step that works as an agent."""
        for name in tools:
            if name not in self._flow.uses:
                raise RuntimeError(f"'{name}' is not in `uses` of this flow")
            if self._flow.approvals.asks(name, None, self.run.approvals, exposed=self.run.exposure.seen):
                raise RuntimeError(f"'{name}' may need an approval, so a step has to call it itself")
        return tools

    async def _lend(self, name: str, args: dict[str, Any]) -> str:
        try:
            found = await self.call(name, **args)
        except StepFailed as e:
            return to_json({"error": "failed", "message": str(e)})
        return found if isinstance(found, str) else to_json(found)

    # --- what the framework and the engine do in their own way ---

    def _pause(self, ask: dict[str, Any]) -> None:
        raise Paused([ask])

    def _report(self, kind: str, data: dict[str, Any]) -> None:
        raise NotImplementedError

    async def _invoke(
        self, tool: str, args: dict[str, Any], call: str, digest: str, said: dict[str, Any] | None
    ) -> str:
        raise NotImplementedError

    async def _think(
        self, prompt: str, answer: type[BaseModel] | None, instructions: str | None, tools: Sequence[str]
    ) -> Any:
        raise NotImplementedError


class AnyFlow(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def uses(self) -> tuple[str, ...]: ...
    def runner(self, parts: Parts) -> Runner: ...


@dataclass(frozen=True)
class Parts:
    """What the application lends to flows."""

    tools: Registry
    settings: Settings
    approvals: Approvals
    actions: ActionService
    records: FlowRecords
    saver: Any = None  # of LangGraph


class Runner:
    """Runs one flow, for one engine."""

    engine = ""
    keeps: Literal["run", "conversation"] = "run"
    editable: tuple[str, ...] = ()
    diagram = ""

    def __init__(self, flow: AnyFlow, parts: Parts) -> None:
        self.name, self.description, self.uses = flow.name, flow.description, flow.uses
        self.tools, self.settings, self.approvals, self.actions, self.records = (
            parts.tools,
            parts.settings,
            parts.approvals,
            parts.actions,
            parts.records,
        )
        self.saves = parts.settings.flows.of(flow.name) == "steps"

    async def run(
        self, run: RunContext, call: str, request: str, steps: Callable[..., BaseSteps], pause: Callable[[dict[str, Any]], list[dict[str, str]]]
    ) -> str:  # fmt: skip
        """`steps` makes what the steps get. `pause` asks the user: it raises, and once there are decisions it returns them."""
        try:
            kept = Kept(
                await self.records.begin(run, call, self.name, self.engine, keeps=self.keeps), self.records
            )
        except Conflict as e:  # nothing was done
            return e.message
        data = kept.data
        if "outcome" in data:  # it had ended when the process died
            return data["outcome"]
        request = data.setdefault("request", request)
        data.setdefault("round", call)
        if waiting := data.get("waiting"):
            await self._answered(kept, waiting, pause(waiting))
        while True:
            try:
                return await self._end(kept, "completed", await self.drive(kept, request, run, steps))
            except Paused as p:
                n = data["n"] = data.get("n", 0) + 1
                waiting = data["waiting"] = {"n": n, "asks": p.asks}
                await kept.save("waiting")
                await self._answered(kept, waiting, pause(waiting))
            except StepFailed as e:
                return await self._end(kept, "failed", str(e))
            except (OutcomeUnknown, ArgumentsChanged, ActionUnresolved) as e:
                if isinstance(e, ActionUnresolved) and not await self.actions.has_entries(kept.flow.id):
                    return await self._end(
                        kept, "failed", e.message
                    )  # it has done nothing yet, so there is nothing to go on with
                await kept.save("held", e.code)
                raise NeedsOperator(HELD[e.code] + OPERATOR) from e

    async def _end(self, kept: Kept, status: str, outcome: str) -> str:
        kept.data["outcome"] = outcome
        await kept.save(status)
        return outcome

    @staticmethod
    async def _answered(kept: Kept, waiting: dict[str, Any], decisions: list[dict[str, str]]) -> None:
        """Saved before the flow goes on: a process that takes over does not get the decisions again."""
        said, i = kept.data.setdefault("said", {}), 0
        for ask in waiting["asks"]:
            n = len(ask["pause"]["shown"]) if "pause" in ask else 1
            earlier = said.get(ask["call"], {}).get("answers", {})
            answers = (
                {**earlier, ask["pause"].get("id", ""): decisions[i : i + n]} if "pause" in ask else earlier
            )
            said[ask["call"]] = {
                "digest": ask["digest"],
                "said": decisions[i : i + n],
                "pause": ask.get("pause"),
                "answers": answers,
            }
            i += n
        kept.data.pop("waiting", None)
        await kept.save("running")

    async def drive(self, kept: Kept, request: str, run: RunContext, steps: Callable[..., BaseSteps]) -> str:
        """Runs it to its end. Raises `Paused` when the user has to decide something."""
        raise NotImplementedError

    async def state(self, flow: FlowRun) -> dict[str, Any]:
        raise NotImplementedError

    async def history(self, flow: FlowRun, limit: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def edit(self, flow: FlowRun, values: dict[str, Any], dry: bool) -> None:
        raise Conflict("the values of this flow cannot be changed; flows written with LangGraph allow it")


def progress(report: Callable[[str, dict[str, Any]], None], flow: str, call: str, at: int, step: str) -> None:
    report("tool.progress", {"tool": flow, "call_id": call, "progress": at, "total": None, "message": step})


class Flows(dict[str, AnyFlow]):
    def add(self, flow: AnyFlow) -> None:
        if flow.name in self:
            raise RuntimeError(f"two flows are called '{flow.name}'")
        self[flow.name] = flow

    def join(self, parts: Parts, tool: Callable[[Runner], Any]) -> None:
        """Offer them as tools. A flow whose tools are not all switched on is left out."""
        tools = parts.tools
        for flow in self.values():
            if missing := [x for x in flow.uses if x not in tools]:
                log.warning(
                    "a flow is left out, because tools it uses are off",
                    extra={"flow": flow.name, "missing": missing},
                )
                continue
            if nested := [x for x in flow.uses if x in self]:
                raise RuntimeError(f"the flow '{flow.name}' uses another flow: {', '.join(nested)}")
            runner = flow.runner(parts)
            tools.add(source=FLOW)(tool(runner))
            registered = tools[flow.name]
            registered.uses, registered.diagram, registered.runner = flow.uses, runner.diagram, runner


async def begun(tools: Registry, run: RunContext, name: str, call: str) -> bool:
    """Whether this call is a flow that goes on. It was let through when it began; to refuse it now would leave it half done."""
    runner = tools[name].runner if name in tools else None
    return bool(runner) and await outside("flow begun", bool, lambda: runner.records.begun(run, call))


class FlowsOfRuntime:
    """What a runtime tells about flows, see `AgentRuntime`."""

    _tools: Registry
    flow_saver: Any = None

    @property
    def registry(self) -> Registry:
        return self._tools

    def _runner(self, name: str) -> Runner | None:
        found = self._tools.get(name)
        return found.runner if found else None

    def flow_about(self, name: str) -> dict[str, Any]:
        runner = self._runner(name)
        return {
            "engine": runner.engine if runner else None,
            "editable": list(runner.editable) if runner else [],
        }

    async def flow_state(self, flow: FlowRun) -> dict[str, Any]:
        runner = self._runner(flow.name)
        return await runner.state(flow) if runner and runner.engine == flow.engine else {}

    async def flow_history(self, flow: FlowRun, limit: int) -> list[dict[str, Any]]:
        runner = self._runner(flow.name)
        return await runner.history(flow, limit) if runner and runner.engine == flow.engine else []

    async def flow_edit(self, flow: FlowRun, values: dict[str, Any], dry: bool = False) -> None:
        runner = self._runner(flow.name)
        if not runner or runner.engine != flow.engine:
            raise Conflict(f"the flow '{flow.name}' is switched off or gone")
        await runner.edit(flow, values, dry)

    async def forget_flows(self, flows: Sequence[FlowRun]) -> None:
        for flow in flows:
            if flow.engine == "langgraph" and self.flow_saver is not None:
                await self.flow_saver.adelete_thread(flow.id)
