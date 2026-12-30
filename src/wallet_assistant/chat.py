"""A conversation with an agent in the terminal: `wallet-assistant-admin chat`.

The agent runs in this process, with the configuration and the database of the application. It shows every model call, its
reasoning, tool calls with arguments and results, search results, guardrails, plans and approvals while they happen.
`--print` asks one question instead and writes the answer to standard output, for scripts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from wallet_assistant.adapters.extras import needs
from wallet_assistant.application.client_headers import select
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.application.runs import approval_view
from wallet_assistant.bootstrap import Container, build
from wallet_assistant.config import Settings
from wallet_assistant.domain.errors import AgentburstError, ValidationFailed
from wallet_assistant.domain.models import Principal, Run, RunStatus, Scope

with needs("the terminal chat", "chat"):
    from textual import on, work
    from textual.app import App, ComposeResult
    from textual.containers import Horizontal, Vertical, VerticalScroll
    from textual.content import Content
    from textual.screen import ModalScreen
    from textual.theme import Theme
    from textual.widget import Widget
    from textual.widgets import Button, Collapsible, Footer, Input, Label, Markdown, OptionList, Static
    from textual.widgets.option_list import Option

SHELLS = ("execute", "run_command")
Decide = dict[str, Any]


# --- the agent, without a server ---


@dataclass
class Talk:
    """One conversation at a time, on the services of the application."""

    c: Container
    me: Principal
    agent: str
    thread: str | None = None
    run: str | None = None
    images: list[str] = field(default_factory=list)  # for the next message

    async def attach(self, path: str) -> None:
        if not self.c.settings.features.images:
            raise ValidationFailed("features.images is off")
        path = os.path.expanduser(path.strip().strip("'\""))  # noqa: ASYNC240 - looks at no file
        try:
            data = await asyncio.to_thread(Path(path).read_bytes)
        except OSError as e:
            raise ValidationFailed(f"{path} cannot be read: {e.strerror}") from None
        self.images.append((await self.c.images.add(self.me, data)).id)

    async def ask(self, text: str) -> str:
        """Start a run. Its events come from `events`."""
        message: dict[str, Any] = {"role": "user", "content": text} | (
            {"images": self.images} if self.images else {}
        )
        run = await self.c.runs.create(self.me, self.agent, [message], thread_id=self.thread)
        self.images = []
        self.thread, self.run = run.thread_id, run.id
        self.c.runs.start_inline(run.id)
        return run.id

    async def decide(self, decisions: list[Decide]) -> str | None:
        """Continue the run that waits. Returns the position after which its new events come."""
        if not self.run:
            return None
        seen = await self.c.runs.position(self.run)
        await self.c.runs.resume(self.me, self.run, decisions, enqueue=False)
        self.c.runs.start_inline(self.run)
        return seen

    async def stop(self) -> None:
        if self.run:
            await self.c.runs.cancel(self.me, self.run)

    async def earlier(self, run: Run) -> list[RunEvent]:
        """What is left of a finished run: its events if this process saw them, otherwise its outcome."""
        if await self.c.runs.position(run.id):
            return [e async for e in self.c.runs.events(self.me, run.id)]
        if run.status == RunStatus.INTERRUPTED:
            return [
                RunEvent(
                    "run.interrupted",
                    {"approvals": [approval_view(a) for a in await self.c.runs.approvals(run.id)]},
                )
            ]
        return [RunEvent(f"run.{run.status}", {"output": run.output, "error": run.error, "usage": run.usage})]


def here(settings: Settings) -> Settings:
    """The same configuration for one process: nobody else takes part in the conversation."""
    memory = {
        n: getattr(settings, n).model_copy(update={"backend": "memory"})
        for n in ("queue", "eventbus", "rate_limit")
    }
    quiet = settings.telemetry.model_copy(update={"metrics_port": 0, "banner": False})
    seen = settings.features.model_copy(update={"playground": True})  # the trace.* events
    return settings.model_copy(update={**memory, "telemetry": quiet, "features": seen})


def headers(given: Iterable[str]) -> dict[str, str]:
    pairs = [line.partition(":") for line in given]
    if bad := [name for name, colon, _ in pairs if not colon]:
        raise SystemExit(f"write headers as 'Name: value', not {bad[0]!r}")
    return {name.strip(): value.strip() for name, _, value in pairs}


def pretty(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def passages(text: str) -> list[dict[str, Any]] | None:
    data = parsed(text)
    return (
        data if isinstance(data, list) and data and isinstance(data[0], dict) and "text" in data[0] else None
    )


def gist(args: dict[str, Any]) -> str:
    return ", ".join(
        v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in args.values()
    ).replace("\n", " ")


def took(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f} s"


def spent(usage: dict[str, Any]) -> str:
    return f"{usage.get('input_tokens', 0):,} tokens in, {usage.get('output_tokens', 0):,} out"


def reason(kind: str, data: dict[str, Any]) -> str:
    """Why a run ended without an answer."""
    if kind == "run.failed":
        return f"The run failed: {(data.get('error') or {}).get('message', 'no reason was given')}"
    if kind == "run.expired":
        return "The time to decide is over. What was not approved was not done."
    return "The run was stopped."


# --- one question, for scripts ---


async def once(talk: Talk, question: str, *, approve: bool, as_json: bool) -> int:
    """The answer goes to standard output, the steps to standard error. 1: failed, 2: it needs a decision."""

    def step(text: str) -> None:
        if not as_json:
            print(text[:400], file=sys.stderr, flush=True)

    run, after, written, asked = await talk.ask(question), None, False, dict[str, str]()
    while True:
        waiting: list[dict[str, Any]] = []
        async for e in talk.c.runs.events(talk.me, run, after):
            d = e.data
            if as_json:
                print(json.dumps({"type": e.type, **d}, ensure_ascii=False, default=str), flush=True)
            match e.type:
                case "message.delta" if not as_json:
                    print(d.get("text", ""), end="", flush=True)
                    written = True
                case "trace.call":
                    asked[d["call_id"]] = d["tool"]
                    step(f"> {d['tool']}({gist(d['args'])})")
                case "trace.result":
                    step(f"< {asked.get(d['call_id'], 'result')}: {' '.join(d['text'].split())}")
                case "trace.guardrail":
                    step(f"! guardrail {d['rule']}: {d['text']}")
                case "run.interrupted":
                    waiting = d["approvals"]
                case "run.succeeded":
                    if not as_json:
                        print("" if written else d.get("output") or "")
                    return 0
                case "run.failed" | "run.cancelled" | "run.expired":
                    print(reason(e.type, d), file=sys.stderr)
                    return 1
        for a in waiting:
            print(f"? {a['summary']}", file=sys.stderr)
        if not waiting or not approve or any("approve" not in a["allowed_decisions"] for a in waiting):
            await talk.stop()
            print(
                "It needs a decision, so the run was stopped. --approve says yes to every call.",
                file=sys.stderr,
            )
            return 2
        after = await talk.decide([{"approval_id": a["id"], "type": "approve"} for a in waiting])


# --- the pieces of a conversation ---


class Step(Collapsible):
    """A line about something that happened, with the details below it."""

    def __init__(self, name: str, *, open_: bool = False, classes: str = "") -> None:
        self.box = Vertical(classes="details")
        super().__init__(self.box, title="", collapsed=not open_, classes=f"step {classes}")
        self.label, self.about, self.result = name, "", ""
        self.began = time.time()

    def on_mount(self) -> None:
        self.say()

    def say(self, about: str | None = None, result: str | None = None) -> None:
        self.about = self.about if about is None else about
        self.result = self.result if result is None else result
        room = max(20, self.app.size.width - len(self.label) - len(self.result) - 14)
        about_ = self.about if len(self.about) <= room else self.about[: room - 1] + "…"
        title: Any = Content.assemble(
            (self.label, "bold"), "  ", (about_, "$text-muted"), "  ", (self.result, "$text-muted")
        )
        self.title = title

    async def add(self, heading: str, text: str, classes: str = "") -> None:
        parts: list[Widget] = [Label(heading, classes="heading", markup=False)] if heading else []
        await self.box.mount(*parts, VerticalScroll(Static(text, markup=False), classes=f"text {classes}"))


class Ask(Vertical, can_focus=True):
    """A call that waits for the user, or a question to them."""

    BINDINGS: ClassVar[Any] = [("a", "choose('approve')", "Approve"), ("r", "choose('reject')", "Reject")]

    def __init__(self, approval: dict[str, Any], done: Callable[[Decide], None]) -> None:
        super().__init__(classes="ask")
        self.approval, self.done, self.decided = approval, done, False
        self.allowed, self.args = approval["allowed_decisions"], approval.get("args") or {}
        self.question = "answer" in self.allowed
        self.options = [str(o) for o in self.args.get("options") or []]
        self.fields: dict[str, Any] = (self.args.get("form") or {}).get(
            "properties"
        ) or {}  # of an MCP server

    def _form(self) -> str:
        lines = []
        for name, f in self.fields.items():
            wanted = " | ".join(map(str, f.get("enum") or [])) or f.get("type", "string")
            lines.append(f"{name} ({wanted}){': ' + f['description'] if f.get('description') else ''}")
        return "\n".join(lines)

    def _filled(self, text: str) -> str:
        """`12, yes` for a form with two fields; JSON goes through as it is."""
        if len(self.fields) < 2 or text.startswith("{"):
            return text
        return json.dumps(
            dict(zip(self.fields, (x.strip() for x in text.split(",")), strict=False)), ensure_ascii=False
        )

    def compose(self) -> ComposeResult:
        if self.question:
            yield Label(
                str(self.args.get("question") or self.approval["summary"]), classes="heading", markup=False
            )
            if self.args.get("url"):
                yield Static(str(self.args["url"]), markup=False)
            elif self.args.get("connect"):
                yield Static(f"PUT /v1/mcp/servers/{self.args['connect']}/key", markup=False)
            if self.fields:
                yield Static(self._form(), markup=False)
            if self.options:
                yield OptionList(*(Option(Content(o)) for o in self.options))
            yield Input(
                placeholder=f"{', '.join(self.fields)}: separated by commas, then Enter. Empty to skip"
                if len(self.fields) > 1
                else "Your answer, then Enter. Empty to skip"
            )
            return
        yield Label(self.approval["summary"], classes="heading", markup=False)
        yield VerticalScroll(Static(pretty(self.args), markup=False), classes="text")
        with Horizontal(classes="buttons"):
            if "approve" in self.allowed:
                yield Button("Approve (a)", id="approve", compact=True)
            if "reject" in self.allowed:
                yield Button("Reject (r)", id="reject", compact=True)

    def on_mount(self) -> None:
        self.first()

    def first(self) -> None:
        """Enter does nothing here: a line typed too early must not approve anything."""
        target: Widget = self.query_one(OptionList if self.options else Input) if self.question else self
        target.focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return action != "choose" or (
            not self.question and not self.decided and parameters[0] in self.allowed
        )

    def action_choose(self, kind: str) -> None:
        self._decide(kind)

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        self._decide(str(event.button.id))

    @on(Input.Submitted)
    def typed(self, event: Input.Submitted) -> None:
        event.stop()
        self._decide("answer" if event.value.strip() else "reject", self._filled(event.value.strip()) or None)

    @on(OptionList.OptionSelected)
    def picked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._decide("answer", self.options[event.option_index])

    def _decide(self, kind: str, message: str | None = None) -> None:
        if self.decided:
            return
        self.decided = True
        said = {"approve": "Approved", "reject": "Skipped" if self.question else "Rejected"}.get(
            kind, f"Answered: {message}"
        )
        for w in self.query("Button, Input, OptionList, Horizontal"):
            w.remove()
        self.mount(Label(said, classes="quiet", markup=False))
        self.done({"approval_id": self.approval["id"], "type": kind, "message": message})


class Turn(Vertical):
    """What the user wrote and everything that followed, in the order in which it happened."""

    def __init__(self, text: str, decide: Callable[[list[Decide]], Any]) -> None:
        super().__init__(classes="turn")
        self.text, self._decide = text, decide
        self.steps: dict[str, Step] = {}
        self.thoughts: dict[str, tuple[Static, list[str]]] = {}
        self.answer: Markdown | None = None
        self.stream: Any = None
        self.said, self.whole = "", ""
        self.asked: dict[str, Decide] = {}
        self.began = time.monotonic()

    def compose(self) -> ComposeResult:
        yield Static(self.text, classes="mine", markup=False)

    async def _step(self, key: str, name: str, *, open_: bool = False, classes: str = "") -> Step:
        if key not in self.steps:
            await self.finish_text()
            self.steps[key] = Step(name, open_=open_, classes=classes)
            await self.mount(self.steps[key])
        return self.steps[key]

    async def finish_text(self) -> None:
        if self.stream:
            await self.stream.stop()
        self.stream = self.answer = None
        self.said = ""

    async def _say(self, text: str) -> None:
        if not self.answer:
            if not text.strip():
                return
            self.answer = Markdown(classes="answer", open_links=False)
            await self.mount(self.answer)
            self.stream = Markdown.get_stream(self.answer)
        self.said += text
        self.whole += text
        await self.stream.write(text)

    async def apply(self, e: RunEvent) -> None:
        d = e.data
        match e.type:
            case "message.delta":
                await self._say(d.get("text", ""))
            case "trace.model.started":
                s = await self._step(d["id"], d["model"], classes="model")
                sent = "\n\n".join(f"{m['role']}\n{m['text']}" for m in d["prompt"])
                masked = ", personal data masked" if d["masked"] else ""
                await s.add(f"What the model received: {d['messages']} messages{masked}", sent)
                if d["tools"]:
                    await s.add("Tools it may use", ", ".join(d["tools"]))
                s.say("thinking")
            case "trace.reasoning":
                if d["id"] not in self.thoughts:
                    await self.finish_text()
                    text = Static("", markup=False)
                    self.thoughts[d["id"]] = (text, [])
                    box = Collapsible(text, title="Reasoning", collapsed=False, classes="thought")
                    await self.mount(box)
                text, pieces = self.thoughts[d["id"]]
                pieces.append(d["text"])
                text.update("".join(pieces))
            case "trace.model.completed":
                (await self._step(d["id"], "model")).say(spent(d), took(d["seconds"]))
            case "trace.model.failed":
                s = await self._step(d["id"], "model")
                s.add_class("bad")
                s.say(d["error"], took(d["seconds"]))
            case "tool.started":
                s = await self._step(d["call_id"], d["tool"], open_=d["tool"] in SHELLS, classes="tool")
                s.set_class(d.get("source") == "subagent", "sub")
                s.say(result="running")
            case "trace.call":
                s = await self._step(d["call_id"], d["tool"], open_=d["tool"] in SHELLS, classes="tool")
                s.began = d["at"]
                s.say(gist(d["args"]))
                if d["tool"] in SHELLS:
                    await s.add("", f"$ {d['args'].get('command', '')}", "shell")
                elif d["args"]:
                    await s.add("Arguments", pretty(d["args"]))
            case "trace.result":
                s = await self._step(d["call_id"], d["tool"], classes="tool")
                s.say(result=took(max(0.0, d["at"] - s.began)))
                await self._result(s, d["tool"], d["text"])
            case "tool.completed":
                s = await self._step(d["call_id"], d["tool"], classes="tool")
                if d.get("status") == "error":
                    s.add_class("bad")
                    s.say(result="failed")
                elif s.result in ("running", "waits for you"):
                    s.say(result="done")
            case "trace.guardrail":
                s = await self._step(f"guard{len(self.steps)}", "Guardrail", classes="warn")
                s.say(f"{d['rule']}: {d['text']}")
                await s.add(str(d["rule"]), str(d["text"]))
            case "plan":
                s = await self._step("plan", "Plan", open_=True, classes="plan")
                marks = {"completed": "[x]", "in_progress": "[>]"}
                s.say(f"{sum(t['status'] == 'completed' for t in d['todos'])} of {len(d['todos'])} done")
                await s.box.remove_children()
                await s.add(
                    "", "\n".join(f"{marks.get(t['status'], '[ ]')} {t['content']}" for t in d["todos"])
                )
            case "run.interrupted":
                await self.finish_text()
                self.asked = {}
                self._open_steps("waits for you")
                for a in d["approvals"]:
                    await self.mount(Ask(a, lambda x, n=len(d["approvals"]): self._decided(x, n)))
            case "run.succeeded" | "run.failed" | "run.cancelled" | "run.expired":
                await self._end(e.type, d)

    def _open_steps(self, now: str) -> None:
        for s in self.steps.values():
            if s.result in ("running", "waits for you"):
                s.say(result=now)

    async def _result(self, s: Step, tool: str, text: str) -> None:
        if tool in SHELLS:
            await s.add("", text, "shell")
        elif found := passages(text):
            s.say(f"{s.about}, {len(found)} found" if s.about else f"{len(found)} found")
            for p in found:
                score = f"  score {float(p['score']):.2f}" if p.get("score") is not None else ""
                await s.add(
                    f"{p.get('source') or p.get('title') or p.get('document_id') or 'Passage'}{score}",
                    str(p["text"]),
                )
        else:
            data = parsed(text)
            await s.add("Result", pretty(data) if isinstance(data, dict | list) else text)

    def _decided(self, decision: Decide, wanted: int) -> None:
        self.asked[decision["approval_id"]] = decision
        if len(self.asked) == wanted:
            self._decide(list(self.asked.values()))
        else:  # to the next open question
            next(x for x in self.query(Ask) if not x.decided).first()

    async def _end(self, kind: str, d: dict[str, Any]) -> None:
        output = d.get("output") or ""
        if kind == "run.succeeded" and output and output.strip() not in self.whole:
            await self._say(output)  # an answer that was not streamed, such as the one of a guardrail
        await self.finish_text()
        for x in self.query(Ask):
            if not x.decided:
                await x.remove()
        self._open_steps("stopped")
        if kind != "run.succeeded":
            await self.mount(
                Label(reason(kind, d), classes="bad" if kind == "run.failed" else "quiet", markup=False)
            )
        await self.mount(
            Label(f"{spent(d.get('usage') or {})}  {took(time.monotonic() - self.began)}", classes="quiet")
        )


class Choose(ModalScreen[str | None]):
    """One of a list: an agent or a conversation."""

    BINDINGS: ClassVar[Any] = [("escape", "dismiss(None)", "Close")]

    def __init__(self, title: str, options: list[tuple[str, str]]) -> None:
        super().__init__()
        self.heading, self.options = title, options

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.heading, classes="heading")
            yield OptionList(*(Option(Content(text), id=key) for key, text in self.options))

    @on(OptionList.OptionSelected)
    def chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)


# --- the application ---


@dataclass
class Recent(logging.Handler):
    """Log lines would tear the screen apart, so warnings become notices."""

    lines: deque[str] = field(default_factory=lambda: deque(maxlen=20))
    tell: Callable[[str], Any] | None = None

    def __post_init__(self) -> None:
        super().__init__(logging.WARNING)

    __hash__ = object.__hash__

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.name}: {record.getMessage()}"[:300])
        if self.tell:
            self.tell(self.lines[-1])


class Chat(App[None]):
    ENABLE_COMMAND_PALETTE = False
    BINDINGS: ClassVar[Any] = [
        ("escape", "stop", "Stop"),
        ("ctrl+n", "new", "New"),
        ("ctrl+g", "agent", "Agent"),
        ("ctrl+o", "open", "Conversations"),
        ("ctrl+t", "details", "Details"),
        ("ctrl+q", "quit", "Quit"),
    ]
    CSS = """
    Screen { layout: vertical; }
    #top { height: 1; padding: 0 2; background: $panel; }
    #talk { height: 1fr; padding: 1 2; scrollbar-size-vertical: 1; }
    #input { border: round $border-blurred; margin: 0 1; background: $background; }
    #input:focus { border: round $primary; }
    #input:disabled { opacity: 60%; }
    #empty { height: auto; color: $text-muted; }
    Footer { background: $background; }
    .turn { height: auto; margin-bottom: 1; }
    .mine { border-left: thick $primary; padding: 0 1; margin-bottom: 1; text-style: bold; }
    .answer { margin: 0; padding: 0 1; background: transparent; }
    .step, .thought { background: transparent; border: none; padding: 0; margin: 0; height: auto; }
    .step > CollapsibleTitle, .thought > CollapsibleTitle { padding: 0 1; }
    .step Contents { padding: 0 0 0 3; }
    .thought Contents { padding: 0 1 1 3; color: $text-muted; text-style: italic; }
    .thought > CollapsibleTitle { color: $text-muted; }
    .model > CollapsibleTitle { color: $text-muted; }
    .sub { margin-left: 3; }
    .warn > CollapsibleTitle { color: $text-warning; }
    .bad, .bad > CollapsibleTitle { color: $text-error; }
    .details { height: auto; }
    .text { height: auto; max-height: 14; padding: 0 1; background: $surface; scrollbar-size-vertical: 1; }
    .text:focus { background: $boost; }
    .shell { background: #14110f; color: #e8e3da; }
    .heading { text-style: bold; padding: 0 1; }
    .step .heading { text-style: none; color: $text-muted; }
    .quiet { color: $text-muted; padding: 0 1; }
    .ask { height: auto; border: round $warning; padding: 0 1; margin: 1 0; }
    .ask:focus { border: round $primary; }
    .ask Input { border: none; height: 1; padding: 0 1; background: $surface; }
    .ask OptionList { height: auto; max-height: 8; border: none; background: transparent; }
    .buttons { height: 1; margin-top: 1; }
    .buttons Button { margin-right: 2; }
    Choose { align: center middle; }
    Choose > Vertical { width: 80%; max-width: 90; height: auto; max-height: 80%; border: round $primary; background: $background; padding: 1; }
    Choose OptionList { height: auto; max-height: 20; border: none; background: transparent; }
    """

    def __init__(self, talk: Talk, log: Recent, first: str | None = None) -> None:
        super().__init__()
        self.talk, self.recent, self.first = talk, log, first
        self.turn: Turn | None = None
        self.state = "ready"
        self.used = [0, 0]

    def compose(self) -> ComposeResult:
        yield Static(id="top", markup=False)
        yield VerticalScroll(id="talk")
        yield Input(placeholder="Write a message", id="input")
        yield Footer()

    async def on_mount(self) -> None:
        for name, dark, primary in (
            ("wallet-assistant-dark", True, "#e79ac8"),
            ("wallet-assistant-light", False, "#7a2455"),
        ):
            self.register_theme(Theme(name=name, primary=primary, accent=primary, dark=dark))
        self.theme = "wallet-assistant-dark"
        self.recent.tell = lambda line: self.call_later(self.notify, line, severity="warning", markup=False)
        self.query_one("#talk").anchor()
        self.query_one("#input").focus()
        await self._welcome()
        for line in self.recent.lines:
            self.notify(line, severity="warning", markup=False)
        if self.first:
            self.send(self.first)

    async def _welcome(self) -> None:
        agent, config = await self.talk.c.agents.get(self.talk.agent)
        about = {t["name"]: t["description"].split("\n")[0] for t in self.talk.c.runtime.tools()}
        tools = "\n".join(
            f"  {t:<18} {about.get(t, '')}"[: max(40, self.size.width - 6)] for t in config.get("tools", [])
        )
        text = "\n".join(x for x in (agent.name, agent.description, tools and f"\nTools\n{tools}") if x)
        await self.query_one("#talk").mount(Static(text, id="empty", markup=False))
        self._top()

    def _top(self, state: str | None = None) -> None:
        self.state = state or self.state
        asked = self.state == "waiting for your decision"
        with_ = (
            f"   {len(self.talk.images)} image{'s' * (len(self.talk.images) > 1)} attached"
            if self.talk.images
            else ""
        )
        used = f"   {self.used[0]:,} tokens in, {self.used[1]:,} out" if any(self.used) else ""
        self.query_one("#top", Static).update(
            f"{self.talk.agent}   {self.state}{with_}{used}   {self.talk.me.user_id}"
        )
        self.query_one("#input", Input).placeholder = "First decide above" if asked else "Write a message"
        self.query_one("#input", Input).disabled = asked

    @property
    def busy(self) -> bool:
        return self.state != "ready"

    @on(Input.Submitted, "#input")
    def typed(self, event: Input.Submitted) -> None:
        if not event.value.strip():
            return
        if self.busy:
            self.notify("Wait for the answer, or stop it with Escape")
            return
        event.input.value = ""
        if event.value.startswith("/image "):
            self.attach(event.value.removeprefix("/image "))
        else:
            self._top("working")  # at once: a second Enter must not replace this message
            self.send(event.value.strip())

    @work(exclusive=True, group="run")
    async def attach(self, path: str) -> None:
        try:
            await self.talk.attach(path)
        except AgentburstError as e:
            self.notify(e.message, severity="error", markup=False)
        self._top()

    async def _turn(self, text: str) -> Turn:
        for old in self.query("#empty"):
            await old.remove()
        turn = Turn(text, self.answer)
        await self.query_one("#talk").mount(turn)
        return turn

    @work(exclusive=True, group="run")
    async def send(self, text: str) -> None:
        self.turn = await self._turn(text)
        self.query_one("#talk").anchor()
        try:
            await self.talk.ask(text)
        except AgentburstError as e:
            await self.turn.mount(Label(e.message, classes="bad", markup=False))
            self._top("ready")
            return
        await self._follow(None)

    @work(exclusive=True, group="run")
    async def answer(self, decisions: list[Decide]) -> None:
        try:
            after = await self.talk.decide(decisions)
        except AgentburstError as e:  # such as a decision that came too late
            self.notify(e.message, severity="error", markup=False)
            self._top("ready")
            return
        await self._follow(after)

    async def _follow(self, after: str | None) -> None:
        if not (self.turn and self.talk.run):
            self._top("ready")
            return
        self._top("working")
        async for e in self.talk.c.runs.events(self.talk.me, self.talk.run, after):
            await self.turn.apply(e)
            if e.type == "trace.model.completed":
                self.used = [self.used[0] + e.data["input_tokens"], self.used[1] + e.data["output_tokens"]]
                self._top()
        run = await self.talk.c.runs.get(self.talk.me, self.talk.run)
        self._settled(run.status == RunStatus.INTERRUPTED)

    def _settled(self, asked: bool) -> None:
        self._top("waiting for your decision" if asked else "ready")
        if not asked:
            self.query_one("#input").focus()

    async def action_stop(self) -> None:
        if self.busy:
            asked = self.state == "waiting for your decision"
            seen = await self.talk.c.runs.position(self.talk.run) if self.talk.run else None
            await self.talk.stop()
            if asked:  # nobody follows a run that waits
                self.last(seen)

    @work(exclusive=True, group="run")
    async def last(self, seen: str | None) -> None:
        await self._follow(seen)

    def action_details(self) -> None:
        """Open every step, or close all of them."""
        steps = self.query(Step)
        closed = any(s.collapsed for s in steps)
        for s in steps:
            s.collapsed = not closed

    async def _empty(self) -> None:
        await self.query_one("#talk").remove_children()
        self.talk.thread = self.talk.run = self.turn = None
        self.used = [0, 0]

    def _free(self) -> bool:
        if self.busy:
            self.notify("Stop the run with Escape first")
        return not self.busy

    async def action_new(self) -> None:
        if self._free():
            await self._empty()
            await self._welcome()

    @work
    async def action_agent(self) -> None:
        if not self._free():
            return
        agents = await self.talk.c.agents.list(100)
        slug = await self.push_screen_wait(
            Choose("Agents", [(a.slug, f"{a.name}  {a.slug}") for a in agents])
        )
        if slug and slug != self.talk.agent:
            self.talk.agent = slug
            await self.action_new()

    @work
    async def action_open(self) -> None:
        if not self._free():
            return
        threads = await self.talk.c.threads.list(self.talk.me, 50)
        if not threads:
            self.notify("There are no conversations yet")
            return
        shown = [
            (t.id, f"{t.updated_at.astimezone():%Y-%m-%d %H:%M}  {t.title or 'Untitled'}") for t in threads
        ]
        if chosen := await self.push_screen_wait(Choose("Conversations", shown)):
            await self.show(chosen)

    async def show(self, thread: str) -> None:
        c, me = self.talk.c, self.talk.me
        await self._empty()
        agent, _ = await c.agents.get((await c.threads.get(me, thread)).agent_id)
        self.talk.agent, self.talk.thread = agent.slug, thread
        runs = (await c.threads.runs(me, 50, thread_id=thread))[::-1]
        for run in runs:
            self.turn, self.talk.run = (
                await self._turn("\n".join(str(m["content"]) for m in run.input)),
                run.id,
            )
            for e in await self.talk.earlier(run):
                await self.turn.apply(e)
        self.query_one("#talk").anchor()
        self._settled(bool(runs) and runs[-1].status == RunStatus.INTERRUPTED)


async def chat(
    settings: Settings, agent: str = "assistant", user: str = "operator", sent: Iterable[str] = (), question: str | None = None,
    *, approve: bool = False, as_json: bool = False, images: Iterable[str] = (),
) -> int:  # fmt: skip
    log = Recent()
    logging.basicConfig(
        handlers=[log if question is None else logging.StreamHandler()], level=logging.WARNING, force=True
    )
    settings = here(settings)
    given = select(headers(sent), settings.client_headers)
    me = Principal("cli", "cli", frozenset({Scope.ADMIN}), user, given)
    async with build(settings, single_process=True) as c:
        talk = Talk(c, me, agent)
        try:
            await c.agents.get(agent)
            for path in images:
                await talk.attach(path)
            if question is not None:
                try:
                    return await once(talk, question, approve=approve, as_json=as_json)
                finally:
                    await c.runs.shutdown()
        except AgentburstError as e:
            print(f"{e.message}: {agent}" if e.code == "not_found" else e.message, file=sys.stderr)
            return 1
        await Chat(talk, log).run_async()
        # What still runs is stopped. A run that waits for a decision keeps waiting: ctrl+o finds it again.
        if talk.run and (await c.runs.get(me, talk.run)).status in (RunStatus.QUEUED, RunStatus.RUNNING):
            await talk.stop()
        await c.runs.shutdown()
    return 0
