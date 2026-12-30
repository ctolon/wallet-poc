"""The smallest tool: it only reads. Copy this file, then delete it (docs/how-to/add-a-tool.md)."""

from __future__ import annotations

from wallet_assistant.agent_runtime.tools.base import Registry, Toolbox, to_json


def register(tools: Registry, box: Toolbox) -> None:
    @tools.add()
    async def hello_world(name: str) -> str:
        """Greet somebody by name."""
        return to_json({"greeting": f"Hello, {name}!"})
