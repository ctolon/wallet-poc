"""One MCP server: its tools, resources and prompts, and what happens when it needs something from the user.

Every call opens a connection of its own, so any process and any replica of the server can take it. When the server
asks a question, or the user has to sign in first, the call ends with `Pause`. The run is then saved, and the call
goes on from what `Pause` holds as soon as the user has answered, minutes or days later and in any process.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from mcp import Client, MCPError
from mcp.client.oauth import AuthorizationRequiredError
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.dispatcher import ProgressFnT
from mcp_types import HEADER_MISMATCH, ElicitRequest, ElicitResult, Implementation, InputRequiredResult, Tool

from wallet_assistant.adapters.mcp.access import Caller, CredentialStore, McpAccess, SignIn, client
from wallet_assistant.application.ports import Waits
from wallet_assistant.config.settings import McpServer
from wallet_assistant.domain.errors import AgentburstError, Conflict, NotFound, Unavailable, ValidationFailed

ABOUT = Implementation(name="wallet_assistant", version="1.0.0")


@dataclass
class Pause(Waits):
    """What a call waits for. Plain data, because it is stored with the conversation."""

    server: str
    round: int
    questions: dict[
        str, dict[str, Any]
    ]  # by the server's name for each; `connect` when the user has to sign in
    state: str | None = None  # of the server, returned as it came
    live: bool = False  # an older server, which asked over the open connection
    past: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )  # answers from earlier rounds, for older servers

    @property
    def id(self) -> str:
        shown = json.dumps(
            [
                self.server,
                self.round,
                {k: {**q, "url": ""} if k == "connect" else q for k, q in self.questions.items()},
            ],
            sort_keys=True,
        )
        return hashlib.sha256(shown.encode()).hexdigest()

    def dump(self) -> dict[str, Any]:
        return {
            "server": self.server,
            "round": self.round,
            "questions": self.questions,
            "state": self.state,
            "live": self.live,
            "past": self.past,
        }

    def shown(self) -> list[dict[str, Any]]:
        """The questions as arguments of `ask_user`, which every client of this application can show."""
        return [self._shown(q) for q in self.questions.values()]

    def _shown(self, q: dict[str, Any]) -> dict[str, Any]:
        about = {"from": f"mcp:{self.server}"}
        if "connect" in q:
            text = f"{self.server} needs your own account. " + (
                q.get("hint") or ("Sign in there" if q.get("url") else "Save your key for it")
            )
            return {
                "question": f"{text.rstrip('.')}, then choose Done.",
                "options": ["Done"],
                "connect": self.server,
                **({"url": q["url"]} if q.get("url") else {}),
                **about,
            }
        text = f"{self.server} asks: {q.get('message', '')}"
        if q.get("mode") == "url":
            return {
                "question": f"{text} Open the address, then choose Done.",
                "options": ["Done"],
                "url": q["url"],
                **about,
            }
        form = q.get("requestedSchema") or {}
        fields = list((form.get("properties") or {}).values())
        options = [str(x) for x in fields[0].get("enum") or []] if len(fields) == 1 else []
        return {"question": text, **({"options": options} if options else {}), "form": form, **about}

    def answered(self, answers: list[dict[str, str]]) -> Answered:
        """`answers` in the order of `shown`: what the user decided, with the text of forms as JSON."""
        given = dict[str, dict[str, Any]]()
        for (key, q), a in zip(self.questions.items(), answers, strict=True):
            if a["type"] == "reject":
                given[key] = {"action": "decline"}
            elif q.get("mode") == "url" or "connect" in q:
                given[key] = {"action": "accept"}
            else:
                given[key] = {"action": "accept", "content": json.loads(a.get("message") or "{}")}
        return Answered(self, given)


@dataclass
class Answered:
    to: Pause
    given: dict[str, dict[str, Any]]

    @property
    def refused(self) -> bool:
        """The user did not want to connect an account."""
        return self.given.get("connect", {}).get("action") == "decline"


def text_of(blocks: Any, structured: Any = None) -> str:
    """What the model reads. It gets no pictures and sounds from here, only the note that there were some."""
    parts = []
    for b in blocks:
        if b.type == "text":
            parts.append(b.text)
        elif b.type == "resource_link":
            parts.append(f"{b.title or b.name}: {b.uri}")
        elif b.type == "resource":
            parts.append(_content(b.resource))
        else:
            parts.append(f"[{b.type}, {b.mime_type}, not shown]")
    if not any(parts) and structured is not None:
        return json.dumps(structured, ensure_ascii=False)
    return "\n".join(parts)


def _content(resource: Any) -> str:
    text = getattr(resource, "text", None)
    return text if text is not None else f"[{resource.uri}, {resource.mime_type or 'binary'}, not shown]"


def _inside[E: BaseException](error: BaseException, kind: type[E]) -> Iterator[E]:
    """A connection wraps what happened in it in groups."""
    if isinstance(error, kind):
        yield error
    for e in getattr(error, "exceptions", ()):
        yield from _inside(e, kind)


def _web(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")
    )


class McpClient:
    def __init__(self, name: str, settings: McpServer, store: CredentialStore) -> None:
        self.name, self.settings = name, settings
        self.access = McpAccess(name, settings, store)

    # --- for agents ---

    async def tools(self) -> dict[str, Tool]:
        """Every tool by name: from the server, or from the file that pins them."""
        if self.settings.definitions:
            found = json.loads(
                await asyncio.to_thread(Path(self.settings.definitions).read_text, encoding="utf-8")
            )
            return {t["name"]: Tool.model_validate(t) for t in found["tools"]}

        async def send(c: Client, **_: Any) -> dict[str, Tool]:
            out, cursor = dict[str, Tool](), None
            while True:
                page = await c.list_tools(cursor=cursor)
                out |= {t.name: t for t in page.tools}
                if (cursor := page.next_cursor) is None:
                    return out

        return await self._run(None, send)

    async def call(
        self,
        caller: Caller,
        tool: str,
        args: dict[str, Any],
        *,
        given: Answered | None = None,
        asks: bool = False,
        report: ProgressFnT | None = None,
    ) -> tuple[str, bool]:
        """The result as text, and whether the tool failed. Raises `Pause` when the user has to do something first."""

        async def send(c: Client, **more: Any) -> Any:
            try:
                return await c.session.call_tool(
                    tool, args, progress_callback=report, allow_input_required=True, **more
                )
            except MCPError as e:
                if e.code != HEADER_MISMATCH:
                    raise
                await c.list_tools(
                    cache_mode="refresh"
                )  # the server wants some arguments as headers, which its list names
                return await c.session.call_tool(
                    tool, args, progress_callback=report, allow_input_required=True, **more
                )

        r = await self._asking(caller, send, given, asks)
        return text_of(r.content, r.structured_content), bool(r.is_error)

    async def read(
        self, caller: Caller, uri: str, *, given: Answered | None = None, asks: bool = False
    ) -> str:
        if not self._may_read(uri):
            raise NotFound(f"'{uri}' is not among the resources of '{self.name}' that may be read")

        async def send(c: Client, **more: Any) -> Any:
            return await c.session.read_resource(uri, allow_input_required=True, **more)

        r = await self._asking(caller, send, given, asks)
        return "\n".join(_content(x) for x in r.contents)

    def _may_read(self, uri: str) -> bool:
        plain = unquote(unquote(uri))
        return (
            ".." not in plain.split("?")[0].split("/")
            and "\\" not in plain
            and any(fnmatchcase(uri, p) for p in self.settings.resources)
        )

    async def resources(self, caller: Caller) -> list[dict[str, Any]]:
        """Those that may be read, and the patterns of addresses that take values."""

        async def send(c: Client, **_: Any) -> list[dict[str, Any]]:
            out, cursor = list[dict[str, Any]](), None
            while len(out) < 1000:
                page = await c.list_resources(cursor=cursor)
                out += [
                    {"uri": str(r.uri), "name": r.title or r.name, "description": r.description, "mime_type": r.mime_type}
                    for r in page.resources if self._may_read(str(r.uri))
                ]  # fmt: skip
                if (cursor := page.next_cursor) is None:
                    break
            try:
                templates = (await c.list_resource_templates()).resource_templates
            except MCPError:  # not every server has them
                templates = []
            return out + [
                {
                    "uri_template": t.uri_template,
                    "name": t.title or t.name,
                    "description": t.description,
                    "mime_type": t.mime_type,
                }
                for t in templates
            ]

        return await self._run(caller, send)

    # --- for people ---

    async def prompts(self, caller: Caller) -> list[dict[str, Any]]:
        async def send(c: Client, **_: Any) -> list[dict[str, Any]]:
            out, cursor = list[dict[str, Any]](), None
            while True:
                page = await c.list_prompts(cursor=cursor)
                out += [
                    {
                        "name": p.name, "title": p.title or p.name, "description": p.description,
                        "arguments": [{"name": a.name, "description": a.description, "required": bool(a.required)} for a in p.arguments or []],
                    }
                    for p in page.prompts if self._offers(p.name)
                ]  # fmt: skip
                if (cursor := page.next_cursor) is None:
                    return out

        return await self._run(caller, send)

    def _offers(self, prompt: str) -> bool:
        return any(fnmatchcase(prompt, p) for p in self.settings.prompts)

    async def prompt(self, caller: Caller, name: str, args: dict[str, str]) -> list[dict[str, str]]:
        """The messages of a prompt with its values filled in."""
        if not self._offers(name):
            raise NotFound(f"the MCP server '{self.name}' has no prompt '{name}' that is offered here")

        async def send(c: Client, **more: Any) -> Any:
            return await c.session.get_prompt(name, args, allow_input_required=True, **more)

        r = await self._asking(caller, send, None, False)
        return [{"role": m.role, "content": text_of([m.content])} for m in r.messages]

    async def complete(
        self, caller: Caller, prompt: str, argument: str, value: str, known: dict[str, str]
    ) -> list[str]:
        """Suggestions for a value of a prompt while the user types it."""
        if not self._offers(prompt):
            raise NotFound(f"the MCP server '{self.name}' has no prompt '{prompt}' that is offered here")
        from mcp_types import PromptReference

        async def send(c: Client, **_: Any) -> list[str]:
            if not c.server_capabilities.completions:
                return []
            r = await c.complete(
                PromptReference(name=prompt), {"name": argument, "value": value}, known or None
            )
            return list(r.completion.values)

        return await self._run(caller, send)

    # --- the way there ---

    async def _asking(
        self, caller: Caller, send: Callable[..., Awaitable[Any]], given: Answered | None, asks: bool
    ) -> Any:
        """One attempt of a call that may need answers. `given` is what the user said to the last `Pause`."""
        last = given.to if given else None
        round_ = last.round + 1 if last else 1
        if round_ > self.settings.max_questions:
            raise Unavailable(f"the MCP server '{self.name}' keeps asking")
        past, asked = dict(last.past) if last else {}, dict[str, dict[str, Any]]()
        more = dict[str, Any]()
        if given and last and "connect" not in last.questions:
            if last.live:
                past |= given.given
            else:
                more = {
                    "input_responses": {k: ElicitResult.model_validate(v) for k, v in given.given.items()},
                    "request_state": last.state,
                }

        async def answer(_: Any, params: Any) -> ElicitResult:
            """Older servers ask while the call is open. It is ended, and made again once the answer is there."""
            q = params.model_dump(
                mode="json", by_alias=True, exclude_none=True, exclude={"meta", "task", "elicitation_id"}
            )
            key = hashlib.sha256(json.dumps(q, sort_keys=True).encode()).hexdigest()[:16]
            if key in past:
                return ElicitResult.model_validate(past[key])
            asked[key] = q
            return ElicitResult(action="cancel")

        try:
            r = await self._run(caller, send, answer if asks and self.settings.elicitation else None, more)
        except SignIn as e:
            if not asks:
                raise Conflict(
                    f"the user has to connect an account at '{self.name}' first", server=self.name
                ) from e
            raise Pause(
                self.name,
                round_,
                {"connect": {"connect": self.name, "url": e.url, "hint": e.hint}},
                past=past,
            ) from e
        except AgentburstError:
            if not asked:
                raise
            r = None
        if asked:
            raise self._checked(Pause(self.name, round_, asked, live=True, past=past))
        if isinstance(r, InputRequiredResult):
            questions = dict[str, dict[str, Any]]()
            for key, request in (r.input_requests or {}).items():
                if not isinstance(request, ElicitRequest):
                    raise Unavailable(
                        f"the MCP server '{self.name}' wants something this application does not offer ({request.method})"
                    )
                questions[key] = request.params.model_dump(
                    mode="json", by_alias=True, exclude_none=True, exclude={"meta"}
                )
            raise self._checked(Pause(self.name, round_, questions, r.request_state, past=past))
        return r

    def _checked(self, pause: Pause) -> Pause:
        for q in pause.questions.values():
            if q.get("mode") == "url" and not _web(q["url"]):
                raise Unavailable(
                    f"the MCP server '{self.name}' wants the user to open an address that is not https"
                )
        return pause

    async def _run(
        self,
        caller: Caller | None,
        send: Callable[..., Awaitable[Any]],
        answer: Any = None,
        more: dict[str, Any] | None = None,
    ) -> Any:
        more, wait = more or {}, 0.1
        try:
            async with (
                client(await self.access.http(caller), self.settings.timeout) as http,
                Client(
                    streamable_http_client(self.settings.url, http_client=http), read_timeout_seconds=self.settings.timeout,
                    client_info=ABOUT, elicitation_callback=answer, validate_tool_results=False,
                ) as c,
            ):  # fmt: skip
                for _ in range(int(self.settings.timeout) + 1):
                    r = await send(c, **more)
                    if not isinstance(r, InputRequiredResult) or r.input_requests:
                        return r
                    await asyncio.sleep(wait)  # the server is not ready yet and asks for the same call again
                    wait, more = min(wait * 2, 1.0), {"request_state": r.request_state}
                raise Unavailable(f"the MCP server '{self.name}' did not finish")
        except (SignIn, AgentburstError):
            raise
        except Exception as e:  # `Exception`: a cancelled run stays cancelled
            for own in (*_inside(e, SignIn), *_inside(e, AgentburstError)):
                raise own from e
            if caller and self.access.personal:
                for refused in _inside(
                    e, AuthorizationRequiredError
                ):  # the token was taken back, or more rights are needed
                    raise await self.access.sign_in(caller, refused) from e
            for said in _inside(e, MCPError):
                raise Unavailable(f"the MCP server '{self.name}' refused: {said.message}"[:500]) from e
            raise Unavailable(f"the MCP server '{self.name}' did not answer ({type(e).__name__})") from e


class McpServers(dict[str, McpClient]):
    """All servers of the settings, by name."""

    def __init__(self, servers: dict[str, McpServer], store: CredentialStore) -> None:
        super().__init__({name: McpClient(name, s, store) for name, s in servers.items()})
        self._store = store

    def named(self, name: str) -> McpClient:
        if name not in self:
            raise NotFound(f"there is no MCP server '{name}'")
        return self[name]

    async def finish(self, caller: Caller, callback_url: str) -> str:
        """The server the user has just signed in to."""
        state = parse_qs(urlsplit(callback_url).query).get("state", [""])[0]
        name = await self._store.read(f"mcp-state/{state}")
        if not name or name not in self:
            raise ValidationFailed("this sign-in is unknown or over. Start again")
        await self[name].access.finish(caller, callback_url)
        return name
