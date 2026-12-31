"""Keeps a text as a file that the user can download, for graph flows and agents with `artifacts: true`."""

from __future__ import annotations

import re

from pydantic_ai.workspaces import WorkspaceError

from wallet_assistant.agent_runtime.tools.base import Context, Registry, Toolbox, to_json


def register(tools: Registry, box: Toolbox) -> None:
    @tools.add()
    async def save_result(ctx: Context, name: str, content: str) -> str:
        """Give the user a text as a file, such as report.md or list.csv. A file with the same name is replaced."""
        if not re.fullmatch(r"[\w-][\w.-]{0,99}", name):
            return to_json({"error": "invalid", "message": "the name may only have letters, digits, - and ."})
        try:
            await ctx.workspace.write_bytes(f"/artifacts/{name}", content.encode())
        except (OSError, ValueError, WorkspaceError) as e:
            return to_json({"error": "not_saved", "message": f"the file was not saved: {e}"})
        return to_json(name)
