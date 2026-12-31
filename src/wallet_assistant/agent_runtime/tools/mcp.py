"""Tools of MCP servers, and the two that read their resources."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pydantic_ai import Tool
from pydantic_ai.exceptions import ApprovalRequired

from wallet_assistant.adapters.mcp.access import Caller
from wallet_assistant.adapters.mcp.client import Answered, McpClient, McpServers, Pause
from wallet_assistant.agent_runtime.tools.base import Context, Registry, retried, schema_tool, to_json
from wallet_assistant.agent_runtime.trace import progress
from wallet_assistant.application.ports import RunContext
from wallet_assistant.config.settings import Backoff

NEVER = "The user did not connect an account for {}. Go on without it, or say that it is needed."


async def register(tools: Registry, servers: McpServers, hitl: bool, backoff: Backoff) -> None:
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
            tools.add(writes=not s.read_only, source=f"mcp:{name}")(
                _tool(server, found[tool], not s.read_only)
            )
        if s.resources:
            _reading(tools, name, server)


def _tool(server: McpClient, about: Any, writes: bool) -> Tool[Any]:
    async def call(ctx: Context, **args: Any) -> str:
        run = ctx.deps.run

        async def attempt(given: Answered | None) -> str:
            report = progress(about.name, ctx.tool_call_id)
            if writes and run.changes:
                await run.changes()
            text, failed = await server.call(
                caller(run), about.name, args, given=given, asks=not run.ephemeral, report=report
            )
            return to_json({"error": "tool_failed", "message": text}) if failed else text

        return await asking(ctx, server.name, attempt)

    return schema_tool(call, about.name, about.description or about.title, about.input_schema, takes_ctx=True)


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
