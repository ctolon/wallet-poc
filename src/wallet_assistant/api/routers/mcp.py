"""What users do with MCP servers themselves: connect an account, use a prompt, look at resources."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Response

from wallet_assistant.adapters.mcp.access import Caller
from wallet_assistant.api.deps import C, require
from wallet_assistant.api.schemas import McpCallback, McpCompletion, McpKey, McpPromptValues, McpResource
from wallet_assistant.application.runs import user_of
from wallet_assistant.domain.errors import BadRequest
from wallet_assistant.domain.models import Principal, Scope

router = APIRouter(prefix="/v1/mcp", tags=["mcp servers"])
Chat = Annotated[Principal, require(Scope.CHAT)]


def _caller(p: Principal) -> Caller:
    return Caller(user_of(p), p.client_headers or {})


@router.get("/servers")
async def list_servers(c: C, p: Chat) -> dict[str, Any]:
    """`connected` is null for servers that need no account of the user."""
    who = _caller(p)
    return {
        "data": [
            {
                "name": name, "auth": s.settings.auth.type if s.settings.auth else None, "hint": s.settings.auth.hint if s.settings.auth else "",
                "connected": await s.access.connected(who), "prompts": bool(s.settings.prompts), "resources": bool(s.settings.resources),
            }
            for name, s in c.runtime.mcp.items()
        ]
    }  # fmt: skip


@router.post("/servers/{name}/connect")
async def connect(name: str, c: C, p: Chat) -> dict[str, str]:
    """Where the user signs in. The page they come back to sends its own address to `/v1/mcp/callback`."""
    started = await c.runtime.mcp.named(name).access.sign_in(_caller(p))
    if not started.url:
        raise BadRequest(f"'{name}' takes a key: PUT /v1/mcp/servers/{name}/key")
    return {"url": started.url}


@router.post("/callback")
async def finish_sign_in(body: McpCallback, c: C, p: Chat) -> dict[str, str]:
    """Works only for the user who started the sign-in, so that nobody can be made to connect a stranger's account."""
    name = await c.runtime.mcp.finish(_caller(p), body.url)
    await _note(c, p, "mcp.connected", name)
    return {"server": name}


@router.put("/servers/{name}/key", status_code=204, response_class=Response)
async def set_key(name: str, body: McpKey, c: C, p: Chat) -> None:
    """Stored encrypted. It is never returned."""
    await c.runtime.mcp.named(name).access.set_key(_caller(p), body.key.get_secret_value().strip())
    await _note(c, p, "mcp.connected", name)


@router.delete("/servers/{name}/connection", status_code=204, response_class=Response)
async def disconnect(name: str, c: C, p: Chat) -> None:
    """Forgets the user's tokens or key, and takes the tokens back at the sign-in service if it can do that."""
    await c.runtime.mcp.named(name).access.disconnect(_caller(p))
    await _note(c, p, "mcp.disconnected", name)


async def _note(c: Any, p: Principal, what: str, name: str) -> None:
    async with c.uow() as uow:
        await c.audit.record(uow, c.audit.ref(user_of(p)), what, f"mcp:{name}", by=p.kind)
        await uow.commit()


@router.get("/servers/{name}/prompts")
async def list_prompts(name: str, c: C, p: Chat) -> dict[str, Any]:
    return {"data": await c.runtime.mcp.named(name).prompts(_caller(p))}


@router.post("/servers/{name}/prompts/{prompt}")
async def fill_prompt(name: str, prompt: str, body: McpPromptValues, c: C, p: Chat) -> dict[str, Any]:
    """The messages of the prompt with these values. Send them as `input` of a run, once the user has seen them."""
    return {"messages": await c.runtime.mcp.named(name).prompt(_caller(p), prompt, body.arguments)}


@router.post("/servers/{name}/prompts/{prompt}/complete")
async def complete(name: str, prompt: str, body: McpCompletion, c: C, p: Chat) -> dict[str, list[str]]:
    """Suggestions while the user types a value."""
    return {
        "values": await c.runtime.mcp.named(name).complete(
            _caller(p), prompt, body.argument, body.value, body.arguments
        )
    }


@router.get("/servers/{name}/resources")
async def list_resources(name: str, c: C, p: Chat) -> dict[str, Any]:
    return {"data": await c.runtime.mcp.named(name).resources(_caller(p))}


@router.post("/servers/{name}/resources/read")
async def read_resource(name: str, body: McpResource, c: C, p: Chat) -> dict[str, str]:
    return {"uri": body.uri, "text": await c.runtime.mcp.named(name).read(_caller(p), body.uri)}
