"""One queue for each kind of job, so that every kind can have workers of its own."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from wallet_assistant.application.knowledge import DOCUMENT_JOB
from wallet_assistant.application.ports import Job, JobHandler, MessageQueue
from wallet_assistant.application.runs import RUN_JOB, WEBHOOK_JOB
from wallet_assistant.application.sources import SYNC_JOB

ROLES = {
    RUN_JOB: "runs",
    DOCUMENT_JOB: "documents",
    SYNC_JOB: "documents",
    WEBHOOK_JOB: "webhooks",
}


class JobQueues:
    def __init__(self, make: Callable[[str], MessageQueue]) -> None:
        self._of = {role: make(role) for role in dict.fromkeys(ROLES.values())}

    async def start(self) -> None:
        for queue in self._of.values():
            await queue.start()

    async def publish(self, job: Job) -> None:
        await self._of[ROLES[job.kind]].publish(job)

    async def consume(self, role: str, handler: JobHandler) -> None:
        """Run until cancelled."""
        await self._of[role].consume(handler)

    async def ping(self) -> None:
        await asyncio.gather(*(q.ping() for q in self._of.values()))

    async def close(self) -> None:
        for queue in self._of.values():
            await queue.close()
