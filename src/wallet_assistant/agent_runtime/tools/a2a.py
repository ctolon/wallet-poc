"""Other A2A agents as tools."""

from __future__ import annotations

from typing import Any

import httpx
from a2a.client import ClientConfig, create_client
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState
from pydantic_ai import Tool

from wallet_assistant.agent_runtime.forwarding import forwarded
from wallet_assistant.agent_runtime.tools.base import Registry, schema_tool, to_json
from wallet_assistant.config.settings import A2APeer
from wallet_assistant.domain.errors import Unavailable
from wallet_assistant.domain.models import new_id


def register(tools: Registry, peers: dict[str, A2APeer], timeout: float) -> None:
    for name, peer in peers.items():
        tools.add(writes=not peer.read_only, source=f"a2a:{name}")(_ask(name, peer, timeout))


def _ask(name: str, peer: A2APeer, timeout: float) -> Tool[Any]:
    async def ask(message: str) -> str:
        headers = {k: v.get_secret_value() for k, v in peer.headers.items()}
        headers |= forwarded(peer.forward_headers, headers)
        state, texts = TaskState.TASK_STATE_UNSPECIFIED, {}
        try:
            async with httpx.AsyncClient(headers=headers, timeout=timeout) as http:
                client = await create_client(peer.url, ClientConfig(streaming=False, httpx_client=http))
                sent = Message(message_id=new_id(), role=Role.ROLE_USER, parts=[Part(text=message)])
                async for reply in client.send_message(SendMessageRequest(message=sent)):
                    if reply.HasField("message"):
                        texts["message"] = "\n".join(x.text for x in reply.message.parts)
                        state = TaskState.TASK_STATE_COMPLETED
                    if reply.HasField("task"):
                        state = reply.task.status.state
                        texts["status"] = "\n".join(x.text for x in reply.task.status.message.parts)
                        for a in reply.task.artifacts:
                            texts[a.artifact_id] = "\n".join(x.text for x in a.parts)
        except Exception as e:
            raise Unavailable(f"the agent '{name}' did not answer ({type(e).__name__})") from e
        word = TaskState.Name(state).removeprefix("TASK_STATE_").lower()
        return to_json({"state": word, "text": "\n".join(t for t in texts.values() if t)})

    schema = {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}
    return schema_tool(ask, f"ask_{name}", peer.description, schema)
