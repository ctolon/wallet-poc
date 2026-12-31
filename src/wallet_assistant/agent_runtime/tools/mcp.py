"""Tools of MCP servers, and the two that read their resources."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic_ai import Tool
from pydantic_ai.exceptions import ApprovalRequired

from wallet_assistant.adapters.mcp.access import Caller
from wallet_assistant.adapters.mcp.client import Answered, McpClient, McpServers, Pause
from wallet_assistant.agent_runtime.tools.base import Context, Registry, retried, schema_tool, to_json
from wallet_assistant.agent_runtime.trace import progress
from wallet_assistant.application.actions import ActionService, Unclear, asking_run
from wallet_assistant.application.ports import RunContext
from wallet_assistant.config.settings import ActionSettings, Backoff, McpAction
from wallet_assistant.domain.errors import ActionFailed

log = logging.getLogger(__name__)
NEVER = "The user did not connect an account for {}. Go on without it, or say that it is needed."


async def register(
    tools: Registry,
    servers: McpServers,
    hitl: bool,
    backoff: Backoff,
    actions: ActionService,
    rules: ActionSettings,
) -> None:
    for name, server in servers.items():
        s = server.settings
        if s.tools and not s.read_only and not hitl:
            raise RuntimeError(f"MCP server '{name}' is not read_only, so features.hitl must be on")
        found = (
            await retried(server.tools, 3, backoff) if s.tools else {}
        )  # both may be starting at the same time
        if missing := set(s.tools) - set(found):
            raise RuntimeError(f"MCP server '{name}' does not offer: {', '.join(sorted(missing))}")
        for tool in s.tools:
            writes, about = not s.read_only and tool not in s.reads, s.actions.get(tool)
            hint = found[tool].annotations
            changes = writes and (
                about is not None or not (hint and hint.read_only_hint)
            )  # else it is asked about, but not on the ledger
            if changes:
                about = about or McpAction()
                _checked(name, tool, tool in s.actions, about, found, rules)
                if about.lookup:
                    actions.lookup(tool, _lookup(server, about), resend=False)
            tools.add(
                writes=writes,
                source=f"mcp:{name}",
                target=(about.target if about else None) or None,
                operation=about.operation if about else "",
            )(_tool(server, found[tool], actions if changes else None, about or McpAction()))
        if s.resources:
            _reading(tools, name, server)


def _checked(
    server: str, tool: str, described: bool, about: McpAction, found: dict[str, Any], rules: ActionSettings
) -> None:
    where = f"mcp_servers.{server}.actions.{tool}"
    if not described and rules.require_for_mcp_writes:
        raise RuntimeError(
            f"'{tool}' of the MCP server '{server}' changes something: describe it under {where}, or name it in `reads`"
        )
    if not about.key and rules.require_key:
        raise RuntimeError(f"{where} has no `key`, which actions.require_key asks for")
    fields = found[tool].input_schema.get("properties") or {}
    if wrong := [x for x in (*about.target, about.key) if x and x not in fields]:
        raise RuntimeError(f"{where}: the tool has no argument {', '.join(wrong)}")
    if about.lookup and (about.lookup not in found or not about.key):
        raise RuntimeError(f"{where}.lookup needs `key` and a tool that the server offers")
    if not about.key:
        log.warning(
            "a tool of an MCP server takes no idempotency key: a call whose answer is lost waits for an operator",
            extra={"server": server, "tool": tool},
        )


def _key(about: McpAction, key: str) -> dict[str, str]:
    return {about.key: about.key_prefix + hashlib.sha256(key.encode()).hexdigest()[:40]} if about.key else {}


def _says_nothing(text: str) -> bool:
    """Whether a server found nothing. It may say so inside an object, such as {"result": ""}."""

    def empty(value: Any) -> bool:
        return (
            all(empty(v) for v in value.values())
            if isinstance(value, dict)
            else value is False or value in (None, "", [])
        )

    try:
        return empty(json.loads(text))
    except ValueError:
        return not text.strip()


def _lookup(server: McpClient, about: McpAction) -> Callable[[str, str], Awaitable[dict[str, Any] | None]]:
    async def find(user_id: str, key: str) -> dict[str, Any] | None:
        run = asking_run.get()
        if run is None and server.settings.forward_headers:
            return (
                None  # nobody's headers are there, so it is found out when the user asks for something again
            )
        text, failed = await server.call(
            Caller(user_id, run.client_headers if run else {}), about.lookup, _key(about, key)
        )
        return None if failed or _says_nothing(text) else {"text": text}

    return find


def _tool(server: McpClient, about: Any, ledger: ActionService | None, action: McpAction) -> Tool[Any]:
    async def call(ctx: Context, **args: Any) -> str:
        run = ctx.deps.run

        async def attempt(given: Answered | None) -> str:
            report = progress(about.name, ctx.tool_call_id)

            async def send(key: str) -> dict[str, Any]:
                if ledger and run.changes:
                    await run.changes()
                text, failed = await server.call(
                    caller(run),
                    about.name,
                    {**args, **_key(action, key)},
                    given=given,
                    asks=not run.ephemeral,
                    report=report,
                )
                if failed and ledger:
                    raise ActionFailed(text) if action.errors_are_final else Unclear(text)
                return {"text": to_json({"error": "tool_failed", "message": text}) if failed else text}

            done = (
                await ledger.run(run, ctx.tool_call_id or "", about.name, args, send)
                if ledger
                else await send("")
            )
            return (
                done["text"]
                if "text" in done
                else to_json({k: v for k, v in done.items() if k not in ("note", "settled_by")})
            )

        return await asking(ctx, server.name, attempt)

    return schema_tool(
        call, about.name, about.description or about.title, _seen(about.input_schema, action), takes_ctx=True
    )


def _seen(schema: dict[str, Any], action: McpAction) -> dict[str, Any]:
    """The arguments that the model gives."""
    if not action.key:
        return schema
    return {
        **schema,
        "properties": {k: v for k, v in schema["properties"].items() if k != action.key},
        "required": [x for x in schema.get("required", []) if x != action.key],
    }


def _reading(tools: Registry, name: str, server: McpClient) -> None:
    async def list_resources(ctx: Context) -> str:
        return to_json(await server.resources(caller(ctx.deps.run)))

    async def read_resource(ctx: Context, uri: str) -> str:
        run = ctx.deps.run
        return await asking(
            ctx, name, lambda given: server.read(caller(run), uri, given=given, asks=not run.ephemeral)
        )

    list_resources.__name__, read_resource.__name__ = f"{name}_list_resources", f"{name}_read_resource"
    list_resources.__doc__ = f"List what can be read from {name}: addresses, and patterns of addresses."
    read_resource.__doc__ = f"Read one resource of {name} by its address."
    tools.add(source=f"mcp:{name}")(list_resources)
    tools.add(source=f"mcp:{name}")(read_resource)


def caller(run: RunContext) -> Caller:
    return Caller(run.user_id, run.client_headers)


async def asking(ctx: Context, server: str, attempt: Callable[[Answered | None], Awaitable[str]]) -> str:
    """Calls the server, with the user's answers if it has asked before. A new question ends the run until it is answered."""
    given, said = None, ctx.tool_call_metadata or {}
    if "said" in said:  # not the first time, see runtime.py
        given = Pause(**{k: v for k, v in said["pause"].items() if k != "shown"}).answered(said["said"])
        if given.refused:
            return NEVER.format(server)
    try:
        return await attempt(given)
    except Pause as p:
        raise ApprovalRequired(metadata={"pause": {**p.dump(), "shown": p.shown()}}) from None
