"""What an agent may still do for a user who has switched memory off."""

from __future__ import annotations

from typing import Any

TOOLS = {
    "save_memory", "forget_memory", "save_episode", "save_procedure", "search_conversations", "read_conversation",
    "get_first_message", "get_recent_messages", "get_message", "get_conversation_history",
}  # fmt: skip


def without_memory(config: dict[str, Any]) -> dict[str, Any]:
    """The same agent without anything that outlives the conversation."""

    def rest(tools: list[str]) -> list[str]:
        return [t for t in tools if t not in TOOLS]

    return {
        **config,
        "tools": rest(config.get("tools", [])),
        "subagents": [{**s, "tools": rest(s.get("tools", []))} for s in config.get("subagents", [])],
        "long_term_memory": False,
        "files": "scratch" if config.get("files") == "persistent" else config.get("files", "none"),
    }
