"""Jobs as Temporal workflows.

Each job is one workflow with one activity, which lasts as long as the work itself. Temporal shows every run with its
attempts, and starts the activity again when a worker dies. Only identifiers reach Temporal: the conversation stays in
the encrypted checkpoints, and a repeated activity continues after the last finished step.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

HEARTBEAT_SECONDS = 5


@workflow.defn(name="Job")
class JobWorkflow:
    @workflow.run
    async def run(self, kind: str, ref_id: str, job_id: str, attempts: int, lost_after: int) -> None:
        await workflow.execute_activity(
            "handle_job",
            args=[kind, ref_id, job_id],
            start_to_close_timeout=timedelta(days=1),  # the application has its own, shorter limit for a run
            heartbeat_timeout=timedelta(seconds=lost_after),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=0.5),
                maximum_interval=timedelta(seconds=30),
                maximum_attempts=attempts,
            ),
            summary=f"{kind} {ref_id}",
        )


def _activity(handler: JobHandler) -> Callable[..., Any]:
    @activity.defn(name="handle_job")
    async def handle_job(kind: str, ref_id: str, job_id: str) -> None:
        async def work() -> None:
            if (running := await handler(Job(kind, ref_id, job_id))) is not None:
                # Shielded: a worker that stops lets its runs finish, see Worker.run.
                await asyncio.shield(running)

        task = asyncio.create_task(work())
        try:
            while not task.done():
                activity.heartbeat()
                await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS)
        finally:
            task.cancel()
        await task

    return handle_job


class TemporalQueue:
    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings

    async def start(self) -> None:
        key = self._s.api_key
        self._client = await Client.connect(
            self._s.url.get_secret_value(),
            namespace=self._s.namespace,
            api_key=key.get_secret_value() if key else None,
            tls=bool(key),  # Temporal Cloud
        )

    async def publish(self, job: Job) -> None:
        with suppress(WorkflowAlreadyStartedError):  # the outbox published twice
            await self._client.start_workflow(
                JobWorkflow.run,
                args=[job.kind, job.ref_id, job.id, self._s.max_deliveries, self._s.lost_after_seconds],
                id=f"{self._s.topic}-{job.id}",
                task_queue=self._s.topic,
                static_summary=f"{job.kind} {job.ref_id}",
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )

    async def consume(self, handler: JobHandler) -> None:
        worker = Worker(
            self._client,
            task_queue=self._s.topic,
            workflows=[JobWorkflow],
            activities=[_activity(handler)],
            workflow_runner=UnsandboxedWorkflowRunner(),
        )
        await worker.run()

    async def ping(self) -> None:
        if not await self._client.service_client.check_health(timeout=timedelta(seconds=3)):
            raise ConnectionError("Temporal is not serving")

    async def close(self) -> None: ...
