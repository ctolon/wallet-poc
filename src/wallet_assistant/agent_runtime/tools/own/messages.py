"""A tool that changes something: the user approves it, and it happens once. Copy this file, then delete it."""

from __future__ import annotations

from wallet_assistant.adapters.demo.messenger import MockMessenger
from wallet_assistant.agent_runtime.tools.base import Context, Registry, Toolbox, to_json
from wallet_assistant.application.ports import Messenger


def register(tools: Registry, box: Toolbox) -> None:
    messenger: Messenger = MockMessenger()

    # What the user is asked to approve must be exactly what is sent, so every argument is a tool parameter.
    @tools.add(writes=True, target=("to",))
    async def send_message(ctx: Context, to: str, text: str) -> str:
        """Send a message to somebody on the user's behalf.

        The user confirms on their own screen, so do not ask for confirmation in chat. Call it once per
        message and never repeat it after an error that says the outcome is unknown.
        """
        run = ctx.deps.run  # the user's identity comes from the run, never from the model
        result = await box.actions.run(
            run,
            ctx.tool_call_id or "",
            "send_message",
            {"to": to, "text": text},
            lambda key: messenger.send(run.user_id, to, text, key),
        )
        return to_json(result)

    box.actions.lookup("send_message", messenger.find)
