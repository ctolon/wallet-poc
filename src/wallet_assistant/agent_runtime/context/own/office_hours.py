"""The smallest context source: tells the model whether somebody can be reached now. Copy this file, then delete it."""

from __future__ import annotations

from datetime import UTC, datetime

from wallet_assistant.agent_runtime.context import Sources, Wanted
from wallet_assistant.agent_runtime.tools.base import Toolbox


def register(sources: Sources, box: Toolbox) -> None:
    @sources.add("office_hours", title="The support team", max_tokens=100)
    async def office_hours(wanted: Wanted) -> str:
        now = datetime.now(UTC)
        is_open = now.weekday() < 5 and 9 <= now.hour < 17
        return (
            f"{'open' if is_open else 'closed'} now; opening hours are Monday to Friday, 09:00 to 17:00 UTC"
        )
