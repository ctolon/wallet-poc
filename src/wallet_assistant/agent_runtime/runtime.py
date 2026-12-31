"""Runs agents with Pydantic AI and its harness. No other package imports the harness."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import OrderedDict
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from pydantic import TypeAdapter, ValidationError
from pydantic_ai import (
    Agent,
    DeferredToolRequests,
    DeferredToolResults,
    FunctionToolset,
    StructuredDict,
    ToolDenied,
    capture_run_messages,
)
from pydantic_ai import RunContext as AgentContext
from pydantic_ai.exceptions import ModelRetry, UserError
from pydantic_ai.messages import (
    FunctionToolResultEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextContent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.output import ToolOutput
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents, delegated_requests, delegated_results

from wallet_assistant.adapters.llm.factory import build_model
from wallet_assistant.adapters.persistence.checkpoints import Checkpoint
from wallet_assistant.agent_runtime import trace
from wallet_assistant.agent_runtime.approvals import SHELL, Approvals, of_client
from wallet_assistant.agent_runtime.authoring import authoring
from wallet_assistant.agent_runtime.budget import Budget, budget_of, current_budget
from wallet_assistant.agent_runtime.config import AgentConfig, FilePermission
from wallet_assistant.agent_runtime.context import ContextBuilder
from wallet_assistant.agent_runtime.flows.base import FlowsOfRuntime, shown
from wallet_assistant.agent_runtime.flows.steps import Asking, FlowModel, current_asking
from wallet_assistant.agent_runtime.forwarding import current_run
from wallet_assistant.agent_runtime.guards import Guards, RunGuard, current_guard
from wallet_assistant.agent_runtime.harness import (
    DELEGATE,
    HARNESS_TOOLS,
    Asks,
    Harness,
    Report,
    reads_strangers,
)
from wallet_assistant.agent_runtime.images import Images, current_images, refuse_hidden
from wallet_assistant.agent_runtime.model import AsideModel, current_vault, guarded, kept_reasoning
from wallet_assistant.agent_runtime.outside import Outside, outside
from wallet_assistant.agent_runtime.parallel import current_slots, slots
from wallet_assistant.agent_runtime.state import FileStore, StepStore
from wallet_assistant.agent_runtime.steps import (
    PausedSubagents,
    Place,
    ResumableAgent,
    ScriptedAgent,
    StepDone,
    current_place,
    dump,
    restore,
    save_steps,
)
from wallet_assistant.agent_runtime.steps import one_step as stop_after_step
from wallet_assistant.agent_runtime.tools.base import AgentDeps, Registry, rebuild_deps
from wallet_assistant.agent_runtime.tools.builtin import client_tool
from wallet_assistant.application.ports import (
    Decisions,
    Exposure,
    PendingAction,
    RunContext,
    RunEvent,
    RunProbe,
)
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.errors import QuotaExceeded, ValidationFailed
from wallet_assistant.domain.models import ASK_USER, Run, new_id
from wallet_assistant.domain.pii import Find, PiiVault
from wallet_assistant.domain.schemas import ANSWER, misfit

if TYPE_CHECKING:
    from wallet_assistant.agent_runtime.workflows import Work
_REQUESTS = TypeAdapter(DeferredToolRequests)
_RESULTS = TypeAdapter(DeferredToolResults)
STEP_KINDS = {
    "save": None,
    "latest": Checkpoint | None,
    "save_state": None,
    "state": str | None,
    "tidy": None,
}
FILE_KINDS = {"paths": dict[str, int], "read": bytes | None, "write": None, "delete": int}


def _passages(text: str) -> list[dict[str, Any]]:
    try:
        found = json.loads(text)
    except ValueError:
        return []
    return [x for x in found if "document_id" in x] if isinstance(found, list) else []


def _delivers(call: str, schema: dict[str, Any] | None) -> bool:
    """Whether this call is an answer: by the schema of the agent, or in the format of a request."""
    return call == ANSWER or bool(schema and call == schema["title"])


def _text(message: ModelMessage, schema: dict[str, Any] | None = None) -> str:
    """The text of a message. With a response schema the answer is the arguments of the call that delivers it."""
    out = ""
    for p in message.parts:
        if isinstance(p, TextPart):
            out += p.content
        elif isinstance(p, ToolCallPart) and _delivers(p.tool_name, schema):
            return json.dumps(p.args_as_dict(), ensure_ascii=False)
    return out


def _close(messages: list[ModelMessage], answer: Callable[[ModelResponse, ToolCallPart], str | None]) -> int:
    """Answer tool calls that never got a result. Providers refuse a conversation that leaves one open."""
    closed, answered = 0, set[str]()
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if not isinstance(m, ModelResponse):
            answered |= {p.tool_call_id for p in m.parts if isinstance(p, ToolReturnPart)}
            continue
        parts = [
            ToolReturnPart(c.tool_name, text, c.tool_call_id)
            for c in m.tool_calls
            if c.tool_call_id not in answered and (text := answer(m, c)) is not None
        ]
        if parts:
            messages.insert(i + 1, ModelRequest(parts=parts, run_id=m.run_id))
            closed += len(parts)
        answered = set()  # some servers use the same call ids again
    return closed


def _run_of(message: ModelMessage) -> str:
    """Every start and resume needs an id of its own; it begins with the id of our run."""
    return (message.run_id or "").split("/")[0]


def _split(raw: dict[str, Any], ephemeral: bool = False) -> tuple[AgentConfig, bool, dict[str, Any] | None]:
    """The definition of the agent, and what the request of this answer adds to it."""
    return (
        AgentConfig.model_validate({k: v for k, v in raw.items() if k != "request"}),
        ephemeral,
        raw.get("request"),
    )


GENERAL = "Handles a long or complex side task on its own and returns only the result."


async def _listen(ctx: AgentContext[AgentDeps], events: AsyncIterable[Any], source: str = "main") -> None:
    report = ctx.deps.report
    async for event in events:
        match event:
            case (
                PartStartEvent(part=TextPart(content=text)) | PartDeltaEvent(delta=TextPartDelta(content_delta=text))
            ) if text and source == "main":  # fmt: skip
                report(RunEvent("message.delta", {"text": text}))
            case FunctionToolResultEvent(part=p):
                if p.tool_name in ctx.deps.output_tools:
                    continue
                status = "success" if p.outcome == "success" else "error"
                report(
                    RunEvent(
                        "tool.completed",
                        {"tool": p.tool_name, "call_id": p.tool_call_id, "status": status, "source": source},
                    )
                )
                if trace.current.get():
                    text = (
                        p.model_response_str(wrap_if_error=False)
                        if isinstance(p, ToolReturnPart)
                        else str(p.content)
                    )
                    report(
                        RunEvent(
                            "trace.result",
                            {
                                "at": time.time(),
                                "call_id": p.tool_call_id,
                                "tool": p.tool_name,
                                "text": trace.short(text),
                                "source": source,
                            },
                        )
                    )
                if p.tool_name == "search_knowledge" and (found := _passages(str(p.content))):
                    report(RunEvent("sources", {"sources": found}))


async def _listen_to_subagent(ctx: AgentContext[AgentDeps], events: AsyncIterable[Any]) -> None:
    await _listen(ctx, events, "subagent")


class PydanticAgentRuntime(FlowsOfRuntime):
    def __init__(
        self,
        settings: Settings,
        tools: Registry,
        store: StepStore,
        files: FileStore,
        context: ContextBuilder,
        guards: Guards | None,
        trace: Callable[[Run], AbstractContextManager[Any]],
        instrumentation: list[Any],
        load_image: Callable[[str, str], Awaitable[bytes | None]],
        sandbox: Any = None,
        skills: Any = None,
    ) -> None:
        self._s, self._tools = settings, tools
        # What parts of an agent read and write while it thinks goes through these, see outside.py.
        self._store: StepStore = cast(StepStore, Outside(store, "steps", STEP_KINDS))
        self._files: FileStore = cast(FileStore, Outside(files, "files", FILE_KINDS))
        self.durable: Any = None  # the module durable.py, where agents run inside Temporal workflows
        self._trace, self._instrumentation, self._sandbox = trace, instrumentation, sandbox
        self._guards, self._load_image = guards, load_image
        self.mcp: Any = {}  # the MCP servers, for what users do with them
        self.names: Find | None = None  # looks for names before a text is masked
        self._harness = Harness(settings, tools, self._model, context, self._files, sandbox, skills)
        self._harness.aside = lambda model: (
            self.durable.AsideOutside(model) if self.durable else AsideModel(model)
        )
        self._agents: OrderedDict[str, Agent[AgentDeps, Any]] = OrderedDict()

    @property
    def settings(self) -> Settings:
        """What is in use now; it may have changed since the start."""
        return self._s

    @property
    def approvals(self) -> Approvals:
        return self._harness.approvals

    def mount(self, folders: Any) -> None:
        """Folders that agents see besides their own files, see application/artifacts.py."""
        self._harness.folders = folders

    def become(self, other: PydanticAgentRuntime) -> None:
        """Take over the settings, tools and rules of `other`. Runs that are under way keep what they started with."""
        self._s, self._tools, self._guards, self._harness, self.mcp = (
            other._s,
            other._tools,
            other._guards,
            other._harness,
            other.mcp,
        )
        self._agents.clear()

    # --- definitions ---

    def validate(self, config: dict[str, Any], request: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            parsed = AgentConfig.model_validate(config)
        except ValidationError as e:
            raise ValidationFailed(
                "the agent definition is not valid",
                errors=e.errors(include_url=False, include_context=False, include_input=False),
            ) from None
        self._harness.check(parsed)
        if self._s.queue.backend == "temporal" and self._s.queue.temporal_mode == "steps":
            no = [k for k in ("watch_every", "verify_commands", "background_tools") if getattr(parsed, k)]
            if parsed.reminders and parsed.remind_every > 1:
                no.append("remind_every above 1")
            if no:  # they count or wait within one process, and here every step begins anew
                raise ValidationFailed(f"queue.temporal_mode: steps does not work with: {', '.join(no)}")
        if self.durable and (no := [k for k in self.durable.UNSUPPORTED if getattr(parsed, k)]):
            raise ValidationFailed(f"queue.temporal_mode: workflow does not work with: {', '.join(no)}")
        if taken := sorted((request or {}).get("tools", {}).keys() & {*self._tools, *HARNESS_TOOLS, ANSWER}):
            raise ValidationFailed(f"the agent may have tools with these names itself: {', '.join(taken)}")
        try:
            self._build(parsed, False, request)
        except (ValueError, TypeError, UserError) as e:  # such as a response schema the library cannot use
            raise ValidationFailed(f"the agent cannot be built: {e}") from None
        return parsed.model_dump()

    def describe(self, config: dict[str, Any]) -> dict[str, Any]:
        """The parts an agent is made of."""
        c = AgentConfig.model_validate(config)
        skills = c.skills
        parts = self._harness.capabilities(
            c, self._model(c), self._asks(c), main=True, ephemeral=False, skills=skills
        )
        return {
            "model": c.model or self._s.llm.default,
            "tools": self._tools.named(c.tools),
            **({"flow": c.flow} if c.flow else {}),
            "subagents": [s.name for s in c.subagents] + ["general-purpose"] * c.general_purpose_subagent,
            "skills": skills,
            "files": c.files,
            "guards": [*self._guards.judges(c.guards)] if self._guards else [],
            "harness": [type(x).__name__ for x in parts],
        }

    def flows(self) -> dict[str, str]:
        """The graph flows as Mermaid drawings, by name."""
        return {name: t.diagram for name, t in self._tools.items() if t.diagram}

    def tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "description": t.tool.description,
                "writes": t.writes,
                "requires_approval": self._harness.approvals.asks(name),
            }
            for name, t in self._tools.items()
        ]

    def _asks(self, config: AgentConfig) -> Asks:
        return lambda name, args, exposed: self._harness.approvals.asks(
            name, args, config.approvals, exposed=exposed
        )

    def _model(self, config: AgentConfig, alias: str | None = None) -> Model:
        names = [alias or config.model or self._s.llm.default, *config.fallback_models]
        masking = self._s.features.pii_masking
        thinking = None if alias else config.thinking  # a subagent's own model may not support it
        if missing := [name for name in names if name not in self._s.llm.models]:
            raise ValidationFailed(f"llm.models has no '{missing[0]}' any more")
        chosen = [self._s.llm.models[name] for name in names]
        return guarded(
            [
                (build_model(m, config.temperature, thinking), masking and m.is_external, m.keep_reasoning)
                for m in chosen
            ],
            chosen[0].max_retries,
            self._s.retries.model,
        )

    @staticmethod
    def _limits(config: AgentConfig) -> UsageLimits:
        return UsageLimits(request_limit=config.max_model_calls)

    def _agent(self, raw: dict[str, Any], ephemeral: bool) -> Agent[AgentDeps, Any]:
        key = json.dumps([raw, ephemeral, self._harness.skills_at], sort_keys=True)
        if key in self._agents:
            self._agents.move_to_end(key)
            return self._agents[key]
        agent = self._agents[key] = self._build(*_split(raw, ephemeral))
        if len(self._agents) > 64:
            self._agents.popitem(last=False)
        return agent

    def _build(
        self, config: AgentConfig, ephemeral: bool, request: dict[str, Any] | None = None
    ) -> Agent[AgentDeps, Any]:
        asks, strangers = self._asks(config), reads_strangers(config, self._harness.approvals)

        def pick(names: list[str]) -> list[Any]:
            # A one-off conversation cannot be resumed, so tools that wait for approval are left out. A tool
            # switched off since the agent was saved is left out as well.
            return [
                self._tools[n].tool
                for n in self._tools.named(names)
                if not (ephemeral and any(asks(x, None, strangers) for x in self._tools.reach([n])))
            ]

        if ephemeral:
            rules = [
                r.model_copy(update={"mode": "deny"}) if r.mode == "interrupt" else r
                for r in config.file_permissions
            ]
            if strangers:
                rules.insert(0, FilePermission(operations=["write"], paths=["/memories/**"], mode="deny"))
            config = config.model_copy(update={"file_permissions": rules})
            if asks(SHELL, None, strangers):
                config = config.model_copy(update={"sandbox": False})
        model = self._model(config)

        def make(
            name: str,
            prompt: str,
            tools: list[Any],
            *extra: Any,
            uses: Model = model,
            skills: list[str] | None = None,
            scripted: bool = False,
        ) -> Agent[AgentDeps, Any]:
            main = name == "assistant"
            wanted = (request or {}).get("schema") if main else None
            schema = {**wanted, "title": ANSWER} if wanted else config.response_schema if main else None
            code = (
                authoring(config, self._s.agents.code_folder, (request or {}).get("author"))
                if main and not ephemeral
                else None
            )
            answer: Any = (
                ToolOutput(StructuredDict(schema, name=schema["title"]), name=schema["title"])
                if schema
                else str
            )
            own = self._harness.capabilities(
                config, uses, asks, main=main, ephemeral=ephemeral, skills=skills or []
            )
            lasting: list[Any] = []
            if self.durable:
                routed = {name: x.model for part in own for name, x in getattr(part, "choices", {}).items()}
                lasting = [
                    self.durable.durability(
                        self.durable.activity_options(self._s),
                        _listen if main else _listen_to_subagent,
                        routed,
                    )
                ]
            agent: Agent[AgentDeps, Any] = Agent(
                FlowModel(config.flow) if main and config.flow else uses,
                name=name,
                deps_type=AgentDeps,
                output_type=answer if scripted else [answer, *([code.output] if code and code.output and not schema else []), DeferredToolRequests],
                instructions=self._harness.instructions(config, prompt, skills or []),
                toolsets=[FunctionToolset(tools, id="tools")],
                retries=config.max_model_calls,  # a wrong call goes back to the model; the call limit ends it
                capabilities=[
                    Report("main" if main else "subagent"), *([] if scripted or self.durable else [save_steps(self._store)]), *self._instrumentation, *own, *extra, *(code.capabilities if code else []), *lasting
                ],
            )  # fmt: skip
            if wanted:

                @agent.output_validator
                def follows(output: Any) -> Any:
                    if not isinstance(output, DeferredToolRequests) and (wrong := misfit(wanted, output)):
                        raise ModelRetry(f"The answer does not follow the schema. {wrong}")
                    return output

            return agent

        subagents = []
        for s in config.subagents:
            tools = pick(s.tools)
            if s.tools and not tools:
                continue  # everything it could do is switched off
            uses = self._model(config, s.model) if s.model else model
            subagents.append(
                (s.description, make(s.name, s.system_prompt, tools, uses=uses, skills=s.skills))
            )
        if config.general_purpose_subagent:
            subagents.append((GENERAL, make("general-purpose", config.system_prompt, pick(config.tools))))
        delegation = SubAgents(
            agents=[
                SubAgent(
                    ResumableAgent(a, self._store),
                    name=a.name,
                    description=about,
                    usage_limits=self._limits(config),
                )
                for about, a in subagents
            ],
            tool_name=DELEGATE,
            forward_usage=False,  # every agent has its own limits
            forward_deferred_calls=True,
            deferred_state_store=PausedSubagents(self._store),
            event_stream_handler=_listen_to_subagent,
        )
        extra: list[Any] = [delegation] if subagents else []
        if self.durable and subagents:
            extra = [self.durable.Delegation(DELEGATE, subagents, self._store, self._limits(config))]
        theirs = [client_tool(name, **t) for name, t in (request or {}).get("tools", {}).items()]
        if config.delegation_scripts and subagents:
            from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow, WorkflowAgent

            def quiet(names: list[str]) -> list[Any]:
                return pick([n for n in names if not asks(n, None, strangers)])

            team = [
                (
                    s.description,
                    make(
                        s.name,
                        s.system_prompt,
                        quiet(s.tools),
                        uses=self._model(config, s.model) if s.model else model,
                        skills=s.skills,
                        scripted=True,
                    ),
                )
                for s in config.subagents
            ]
            if config.general_purpose_subagent:
                team.append(
                    (
                        GENERAL,
                        make("general-purpose", config.system_prompt, quiet(config.tools), scripted=True),
                    )
                )
            extra.append(
                DynamicWorkflow(
                    agents=[
                        WorkflowAgent(
                            ScriptedAgent(a, _listen_to_subagent),
                            name=str(a.name).replace("-", "_"),
                            description=about,
                        )
                        for about, a in team
                    ],
                    max_agent_calls=config.max_delegations,
                    forward_usage=False,
                    sub_agent_usage_limits=self._limits(config),
                    resource_limits={"max_duration_seconds": self._s.agents.code_seconds},
                )
            )
        agent = make(
            "assistant",
            config.system_prompt,
            [*pick([config.flow] if config.flow else config.tools), *theirs],
            *extra,
            skills=config.skills,
        )
        vars(agent)["team"] = [a for _, a in subagents]
        return agent

    # --- execution ---

    async def probe(self, run: Run, config: dict[str, Any]) -> RunProbe:
        saved = await self._store.latest(run.thread_id)
        if saved is None or saved.run_id != run.id:
            return RunProbe(False, False, [], None)
        messages, schema = restore(saved.messages), config.get("response_schema")
        output = next(
            (t for m in reversed(messages) if isinstance(m, ModelResponse) and _run_of(m) == run.id and (t := _text(m, schema))),
            None,
        )  # fmt: skip
        after = self._next(saved, messages, schema)
        calls = (
            ", ".join(c.tool_name for c in messages[-1].tool_calls)
            if isinstance(messages[-1], ModelResponse)
            else ""
        )
        return RunProbe(
            True, not after, self._pending(saved), output, f"tools: {calls}" if calls else "".join(after)
        )

    async def execute(
        self,
        run: Run,
        config: dict[str, Any],
        ctx: RunContext,
        decisions: Decisions | None,
        resume: bool,
        one_step: bool = False,
    ) -> AsyncIterator[RunEvent]:
        refuse_hidden(self._s, config.get("model"), run.input)
        budget, events = budget_of(run), asyncio.Queue[RunEvent | None]()

        async def work() -> None:
            self._enter(run, config, ctx, events.put_nowait, {})
            current_budget.set(budget)
            stop_after_step.set(one_step)
            messages, results = await self._beginning(run, decisions, resume)
            code = (
                None
                if run.ephemeral
                else authoring(
                    _split(config)[0], self._s.agents.code_folder, (config.get("request") or {}).get("author")
                )
            )
            written: dict[str, Any] = (
                {
                    "capabilities": await code.written(),
                    "workspace": code.workspace,
                    "event_stream_handler": _listen,
                }
                if code
                else {"event_stream_handler": _listen}
            )
            with self._trace(run):
                await self._think(
                    run,
                    config,
                    self._agent(config, run.ephemeral),
                    self._deps(config, ctx, events.put_nowait),
                    messages,
                    results,
                    written,
                )

        task = asyncio.create_task(work())
        task.add_done_callback(lambda _: events.put_nowait(None))
        try:
            while (event := await events.get()) is not None:
                yield event
            try:
                await task
            except StepDone:
                return
            except Exception:
                if budget and budget.spent:  # the framework may have wrapped it in an error of its own
                    raise QuotaExceeded("the token limit of this answer is reached") from None
                raise
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _enter(
        self,
        run: Run,
        config: dict[str, Any],
        ctx: RunContext,
        report: Callable[[RunEvent], None],
        reasoning: dict[Any, Any],
    ) -> None:
        """What the parts of an agent look for while they work."""
        guard = RunGuard(self._guards, ctx, config.get("guards", ())) if self._guards else None
        current_vault.set(PiiVault(self.names))
        current_images.set(Images(lambda id: self._load_image(run.user_id, id), self._s))
        current_run.set(ctx)
        current_guard.set(guard)
        kept_reasoning.set(reasoning)
        trace.report.set(report)
        trace.counts.set(report)
        if guard:
            guard.report = report
        if self._shows_all:
            trace.current.set(report)
        if current_place.get(None) is None:  # a subagent has its own
            current_place.set(Place(run.thread_id, run.id))
            current_slots.set(
                slots(config.get("max_parallel_delegations") or self._s.agents.max_parallel_delegations)
            )
        of_client.set((config.get("request") or {}).get("tools") or {})
        own = _split(config)[0]
        current_asking.set(
            Asking(
                self._model(own),
                self._harness.rendered(own.system_prompt, run.user_id) if own.flow else "",
                own.max_model_calls,
            )
        )

    @property
    def _shows_all(self) -> bool:
        return self._s.features.playground or self._s.features.debug

    @staticmethod
    def _deps(config: dict[str, Any], ctx: RunContext, report: Callable[[RunEvent], None]) -> AgentDeps:
        schema = config.get("response_schema")
        return AgentDeps(
            ctx, report, output_tools=frozenset([ANSWER, *([schema["title"]] if schema else [])])
        )

    async def _beginning(
        self, run: Run, decisions: Decisions | None, resume: bool
    ) -> tuple[list[ModelMessage], DeferredToolResults | None]:
        """The conversation so far with what is new, and what the user decided."""
        saved, guard = await self._store.latest(run.thread_id), current_guard.get()
        messages = restore(saved.messages) if saved else []
        if saved and decisions:
            return messages, self._results(saved, decisions)
        if not resume:
            _close(messages, lambda _, c: "The call was broken off and no result was recorded.")
            for i, m in enumerate(run.input):
                text = (
                    await guard.cleaned(m["content"]) if guard and m["role"] != "assistant" else m["content"]
                )
                messages.append(self._incoming(run.id, i, {**m, "content": text}))
            if flow := (run.request or {}).get(
                "flow"
            ):  # an operator lets it go on, so it is called before a model is asked
                messages.append(
                    ModelResponse(
                        parts=[
                            ToolCallPart(
                                flow["name"], {"request": flow["request"]}, tool_call_id=flow["call"]
                            )
                        ],
                        run_id=run.id,
                    )
                )
        return messages, None

    async def _think(
        self, run: Run, config: dict[str, Any], agent: Agent[AgentDeps, Any], deps: AgentDeps,
        messages: list[ModelMessage], results: DeferredToolResults | None, more: dict[str, Any],
    ) -> None:  # fmt: skip
        asked = sum(isinstance(m, ModelResponse) and _run_of(m) == run.id for m in messages)
        result = await agent.run(
            message_history=messages,
            deferred_tool_results=results,
            deps=deps,
            usage_limits=self._limits(_split(config)[0]),
            usage=RunUsage(requests=asked),  # the limit is for the whole answer, however often it is taken up
            conversation_id=run.thread_id,
            **{"run_id": f"{run.id}/{new_id()}", **more},
        )
        if isinstance(result.output, DeferredToolRequests):
            waiting = _REQUESTS.dump_python(result.output, mode="json")
            await self._store.save(run.thread_id, run.id, dump(result.all_messages()), waiting)
        else:
            if self.durable:  # otherwise every step is saved, see steps.py
                await self._store.save(run.thread_id, run.id, dump(result.all_messages()), None)
            await self._store.tidy(run.thread_id, run.id)

    # --- inside a Temporal workflow, see workflows.py ---

    def enter(self, work: Work) -> None:
        found = work.prepared
        self._enter(found.run, found.config, found.ctx, work.report, work.more.setdefault("reasoning", {}))

    async def _recorded(self) -> dict[str, Any]:
        """What a workflow starts with. Temporal keeps it, so that a repetition sees the same."""
        found = self.durable.current_prepared.get()
        run, ctx = found.run, found.ctx
        refuse_hidden(self._s, found.config.get("model"), run.input)
        messages, results = await self._beginning(run, found.decisions, found.started)
        return {
            "run": {
                "id": run.id,
                "thread_id": run.thread_id,
                "user_id": run.user_id,
                "agent_id": run.agent_id,
                "ephemeral": run.ephemeral,
            },
            "attempt": ctx.attempt,
            "groups": ctx.groups,
            "exposed": ctx.exposure.seen,
            "flow": dict(ctx.flow) if ctx.flow else None,
            "used": run.usage,
            "limit": run.token_limit,
            "config": found.config,
            "messages": dump(messages),
            "results": _RESULTS.dump_python(results, mode="json") if results else None,
            "checked": guard.known() if (guard := current_guard.get()) else None,
        }

    async def think(self, run_id: str, report: Any) -> None:
        begun = await outside("begin", dict[str, Any], self._recorded)
        about, config = begun["run"], begun["config"]
        run = Run(
            about["thread_id"],
            about["agent_id"],
            0,
            about["user_id"],
            [],
            id=run_id,
            ephemeral=about["ephemeral"],
        )

        async def note() -> None:
            found = current_run.get()
            if found:
                await found.exposure.note()

        ctx = RunContext(
            run_id, run.thread_id, run.user_id, run.agent_id, begun["attempt"], run.ephemeral,
            tuple(config.get("knowledge_base_ids", ())), config.get("knowledge") or {},
            approvals=config.get("approvals", {}), groups=tuple(begun["groups"]), lasting=True, flow=begun.get("flow"),
            exposure=Exposure(begun["exposed"], lambda: outside("exposure", None, note)),
        )  # fmt: skip
        live = self.durable.Live(report, begun["used"])
        trace.counts.set(live)
        current_place.set(Place(run.thread_id, run.id))
        current_slots.set(
            slots(config.get("max_parallel_delegations") or self._s.agents.max_parallel_delegations)
        )
        current_run.set(ctx)
        of_client.set((config.get("request") or {}).get("tools") or {})
        if self._shows_all:
            trace.current.set(live)
        agent = self.durable.in_thread(lambda: self._agent(config, run.ephemeral))
        deps = self._deps(config, ctx, live)
        deps.used, deps.checked = live.used, begun["checked"]
        results = _RESULTS.validate_python(begun["results"]) if begun["results"] else None
        with capture_run_messages() as said:
            try:
                await self._think(
                    run,
                    config,
                    agent,
                    deps,
                    restore(begun["messages"]),
                    results,
                    {"run_id": f"{run.id}/{self.durable.workflow_id()}"},
                )
            except BaseException:  # the conversation goes on from what there is
                if said:
                    await self._store.save(run.thread_id, run.id, dump(said), None)
                raise

    async def act(self, work: Work, name: str, args: Any) -> Any:
        found = work.prepared
        if "activities" not in work.more:
            agent = self._agent(found.config, found.run.ephemeral)
            work.more["activities"] = self.durable.activities_of([agent, *vars(agent)["team"]])
        budget: Any = None

        def deps(sent: dict[str, Any]) -> AgentDeps:
            nonlocal budget
            found.ctx.exposure.seen |= sent["exposed"]
            if (guard := current_guard.get()) and sent["checked"]:
                guard.remember(sent["checked"])
            used = sent["used"]
            if found.run.token_limit:
                budget = Budget(
                    found.run.token_limit, used.get("input_tokens", 0) + used.get("output_tokens", 0)
                )
                current_budget.set(budget)
            return AgentDeps(found.ctx, work.report, frozenset(sent["output_tools"]), sent["revisions"], used)

        rebuild_deps.set(deps)
        with self._trace(found.run):
            try:
                return await self.durable.call_activity(work.more["activities"], name, args)
            except Exception:
                if budget and budget.spent:
                    raise QuotaExceeded("the token limit of this answer is reached") from None
                raise

    @staticmethod
    def _waiting(saved: Checkpoint) -> DeferredToolRequests:
        return _REQUESTS.validate_python(saved.pending)

    def _pending(self, saved: Checkpoint | None) -> list[PendingAction]:
        if not saved or not saved.pending:
            return []
        flat = delegated_requests(self._waiting(saved), tool_names=(DELEGATE,))
        out = []
        for c in flat.approvals:
            about = flat.metadata.get(c.tool_call_id, {})
            if flow := about.get("flow"):
                out += [PendingAction(c.tool_call_id, *action) for action in shown(flow)]
            elif pause := about.get("pause"):  # a question of an MCP server, see tools/mcp.py
                out += [
                    PendingAction(c.tool_call_id, pause["round"] * 100 + i, ASK_USER, args)
                    for i, args in enumerate(pause["shown"])
                ]
            else:
                out.append(PendingAction(c.tool_call_id, 0, c.tool_name, c.args_as_dict()))
        return out

    def _results(self, saved: Checkpoint, decisions: Decisions) -> DeferredToolResults:
        waiting = self._waiting(saved)
        flat = delegated_requests(waiting, tool_names=(DELEGATE,))
        answers, more = dict[str, Any](), dict[str, Any]()
        for call, ds in decisions.items():
            about = flat.metadata.get(call, {})
            if about.get("pause") or about.get("flow"):  # the tool itself reads what the user said
                answers[call], more[call] = True, {**about, "said": ds}
            elif ds[0]["type"] == "reject":
                answers[call] = ToolDenied(ds[0]["message"])
            else:
                answers[call] = True
                if ds[0]["type"] == "answer":
                    more[call] = {"answer": ds[0]["message"]}
        given = flat.build_results(approvals=answers)
        given.metadata |= more
        return delegated_results(waiting, given, tool_names=(DELEGATE,))

    async def settle(self, run: Run, config: dict[str, Any], results: dict[str, dict[str, str]]) -> None:
        saved = await self._store.latest(run.thread_id)
        if not saved:
            return

        def answer(response: ModelResponse, call: ToolCallPart) -> str | None:
            sent = results.get(
                _run_of(response), {}
            )  # only what this call's own run did, never another one's
            if sent and call.tool_name == DELEGATE:
                # A subagent keeps its own messages, so its results are reported as the answer to the task.
                done = json.dumps(list(sent.values()))
                return f"The task was broken off. All operations of that request: {done}"
            if parts := [
                v for k, v in sent.items() if k.startswith(f"{call.tool_call_id}.")
            ]:  # what the steps of a flow did
                return f"The flow was broken off. All its operations: {json.dumps(parts)}"
            return sent.get(call.tool_call_id)

        messages = restore(saved.messages)
        if _close(messages, answer):
            # Saved under the earlier run: this one has not started yet.
            await self._store.save(run.thread_id, saved.run_id, dump(messages))

    @staticmethod
    def _incoming(run_id: str, index: int, message: dict[str, Any]) -> ModelMessage:
        text = message["content"]
        if message["role"] == "assistant":
            return ModelResponse(parts=[TextPart(text)], run_id=run_id)
        # Requests that follow each other are merged, so each text carries the run it belongs to.
        about = {
            "run_id": run_id,
            "index": index,
            **({"images": message["images"]} if message.get("images") else {}),
        }
        return ModelRequest(
            parts=[UserPromptPart([TextContent(text, metadata=about)])],
            run_id=run_id,
        )

    # --- inspection ---

    @staticmethod
    def _next(
        saved: Checkpoint | None, messages: list[ModelMessage], schema: dict[str, Any] | None = None
    ) -> list[str]:
        if not saved or not messages:
            return []
        last = messages[-1]
        if saved.pending or (isinstance(last, ModelResponse) and last.tool_calls):
            return ["tools"]
        if any(
            isinstance(p, ToolReturnPart) and p.outcome == "success" and _delivers(p.tool_name, schema)
            for p in last.parts
        ):
            return []  # the structured answer was accepted
        return [] if isinstance(last, ModelResponse) else ["model"]

    async def state(self, thread_id: str, config: dict[str, Any]) -> dict[str, Any]:
        return self._snapshot(thread_id, await self._store.latest(thread_id), config)

    async def history(self, thread_id: str, config: dict[str, Any], limit: int) -> list[dict[str, Any]]:
        return [self._snapshot(thread_id, s, config) for s in await self._store.list(thread_id, limit)]

    async def messages(self, thread_id: str, config: dict[str, Any]) -> list[dict[str, Any]]:
        """What the user and the agent said, including what a summary has replaced in the agent's context."""
        saved, schema = await self._store.latest(thread_id), config.get("response_schema")
        by_run: dict[str, list[dict[str, Any]]] = {}
        for m in self._messages(restore(saved.messages) if saved else [], schema):
            by_run.setdefault(m["run_id"], []).append(m)
        for run_id in await self._store.runs(thread_id):
            if not by_run.get(run_id) or by_run[run_id][0]["role"] != "user":
                earlier = await self._store.latest(thread_id, run_id=run_id)
                found = self._messages(restore(earlier.messages) if earlier else [], schema)
                by_run[run_id] = [m for m in found if m["run_id"] == run_id] or by_run.get(run_id, [])
        order = [*(await self._store.runs(thread_id)), *by_run]
        return [
            {k: m[k] for k in ("id", "role", "content", "run_id", "images") if k in m}
            for run_id in dict.fromkeys(order)
            for m in by_run.get(run_id, [])
            if m["role"] in ("user", "assistant") and (m["content"] or m.get("images"))
        ]

    async def run_ended(self, run_id: str) -> None:
        if self._sandbox and self._s.sandbox.keep == "run":
            await self._sandbox.forget(run_id)
        return

    async def branch(
        self, thread_id: str, run_id: str, target: str, config: dict[str, Any], before: bool = False
    ) -> bool:
        runs = await self._store.runs(thread_id)
        wanted = runs[: runs.index(run_id) + (0 if before else 1)] if run_id in runs else []
        if not wanted:
            return False
        for id in wanted:
            if saved := await self._store.latest(thread_id, run_id=id):
                await self._store.save(target, id, saved.messages)
        for path in await self._files.paths(f"thread/{thread_id}"):
            if path[-1] != "/" and (data := await self._files.read(f"thread/{thread_id}", path)) is not None:
                await self._files.write(f"thread/{target}", path, data)
        return True

    async def delete_thread(self, thread_id: str) -> None:
        await self._store.delete(thread_id)
        for owner in (f"thread/{thread_id}", f"plan/{thread_id}", f"log/{thread_id}"):
            await self._files.delete(owner)
        if self._sandbox:
            await self._sandbox.forget(thread_id)

    async def files(self, user_id: str) -> dict[str, str]:
        """The user's persistent files, by path."""
        owner = self._files.of_user(user_id)
        found = {p: await self._files.read(owner, p) for p in await self._files.paths(owner) if p[-1] != "/"}
        return {p: data.decode(errors="replace") for p, data in found.items() if data is not None}

    async def purge_files(self, before: datetime) -> int:
        return await self._files.purge(before)

    async def delete_files(self, user_id: str) -> int:
        return await self._files.delete(self._files.of_user(user_id))

    def _snapshot(self, thread_id: str, saved: Checkpoint | None, config: dict[str, Any]) -> dict[str, Any]:
        messages, schema = restore(saved.messages) if saved else [], config.get("response_schema")
        return {
            "thread_id": thread_id,
            "checkpoint_id": saved.id if saved else None,
            "created_at": saved.created_at.isoformat() if saved else None,
            "next": self._next(saved, messages, schema),
            "messages": [
                {k: v for k, v in m.items() if k != "run_id"} for m in self._messages(messages, schema)
            ],
            "pending_actions": [{"tool": a.tool, "args": a.args} for a in self._pending(saved)],
        }

    @staticmethod
    def _messages(messages: list[ModelMessage], schema: dict[str, Any] | None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []

        def add(run_id: str, role: str, content: str, **more: Any) -> None:
            index = sum(m["run_id"] == run_id for m in out)
            out.append(
                {"id": f"run-{run_id}-{index}", "role": role, "content": content, "run_id": run_id, **more}
            )

        refused = {
            p.tool_call_id
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart) and p.outcome == "retried"
        }  # it did not follow the schema
        for m in messages:
            if isinstance(m, ModelResponse):
                if any(_delivers(c.tool_name, schema) and c.tool_call_id in refused for c in m.tool_calls):
                    continue
                calls = [
                    {"id": c.tool_call_id, "name": c.tool_name, "args": c.args_as_dict()}
                    for c in m.tool_calls
                ]
                add(_run_of(m), "assistant", _text(m, schema), **({"tool_calls": calls} if calls else {}))
                continue
            for p in m.parts:
                if isinstance(p, UserPromptPart):
                    for x in [p.content] if isinstance(p.content, str) else p.content:
                        if isinstance(x, TextContent):
                            about = x.metadata or {}
                            images = {"images": about["images"]} if about.get("images") else {}
                            add(about.get("run_id", _run_of(m)), "user", x.content, **images)
                elif isinstance(p, ToolReturnPart):
                    text = p.model_response_str(wrap_if_error=False)
                    add(_run_of(m), "tool", text, tool=p.tool_name, tool_call_id=p.tool_call_id)
        return out
