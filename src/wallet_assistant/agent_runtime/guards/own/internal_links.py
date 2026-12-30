"""The smallest guard: internal addresses never reach the user. Copy this file, then delete it."""

from __future__ import annotations

import re

from wallet_assistant.agent_runtime.guards import Checks
from wallet_assistant.application.ports import RunContext

_INTERNAL = re.compile(r"https?://[\w.-]+\.internal\S*")


def register(guards: Checks) -> None:
    @guards.add("internal_links", places=("output",))
    async def internal_links(text: str, run: RunContext) -> str:
        """Return the text to use. To refuse all of it, raise `Refused`."""
        return _INTERNAL.sub("[internal address]", text)
