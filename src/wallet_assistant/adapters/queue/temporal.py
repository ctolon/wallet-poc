"""Jobs as Temporal workflows.

Each job is one workflow. With `temporal_mode: job` it has one activity, which lasts as long as the work itself; with `steps`
it calls for the job again as long as steps follow. Temporal shows every run with its attempts, and starts an activity again
when a worker dies. Only identifiers and names of tools reach Temporal: the conversation stays in the encrypted checkpoints,
and a repeated activity continues after the last finished step.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.converter import DataConverter, DefaultFailureConverterWithEncodedAttributes, ExternalStorage
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

HEARTBEAT_SECONDS = 5


@workflow.defn(name="Job")
class JobWorkflow:
    @workflow.run
    async def run(self, kind: str, ref_id: str, job_id: str, attempts: int, lost_after: int) -> None:
        after = await self._handle(kind, ref_id, job_id, attempts, lost_after, f"{kind} {ref_id}")
        while after:  # a step is done and more follow
            if workflow.info().is_continue_as_new_suggested():
                workflow.continue_as_new(args=[kind, ref_id, job_id, attempts, lost_after])
            after = await self._handle(kind, ref_id, job_id, attempts, lost_after, after)

    async def _handle(
        self, kind: str, ref_id: str, job_id: str, attempts: int, lost_after: int, summary: str
    ) -> str | None:
        return await workflow.execute_activity(
            "handle_job",
            args=[kind, ref_id, job_id],
            result_type=str | None,  # type: ignore[arg-type]
            start_to_close_timeout=timedelta(days=1),  # the application has its own, shorter limit for a run
            heartbeat_timeout=timedelta(seconds=lost_after),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=0.5),
                maximum_interval=timedelta(seconds=30),
                maximum_attempts=attempts,
            ),
            summary=summary,
        )


def _activity(handler: JobHandler) -> Callable[..., Any]:
    @activity.defn(name="handle_job")
    async def handle_job(kind: str, ref_id: str, job_id: str) -> str | None:
        async def work() -> str | None:
            if (running := await handler(Job(kind, ref_id, job_id))) is None:
                return None
            # Shielded: a worker that stops lets its runs finish, see Worker.run.
            done = await asyncio.shield(running)
            return done if done and isinstance(done, str) else None  # only a text means that more follows

        task = asyncio.create_task(work())
        try:
            while not task.done():
                activity.heartbeat()
                await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS)
        finally:
            task.cancel()
        return await task

    return handle_job


async def connect(
    s: QueueSettings, plugins: Sequence[Any] = (), cipher: Any = None, contents: Any = None
) -> Client:
    """With `cipher` everything is encrypted before it leaves this process, and what is large goes to `contents`."""
    more: dict[str, Any] = {}
    if cipher:
        from wallet_assistant.adapters.queue.contents import SealedPayloads

        more["data_converter"] = DataConverter(
            payload_codec=SealedPayloads(cipher),
            failure_converter_class=DefaultFailureConverterWithEncodedAttributes,
            external_storage=ExternalStorage([contents], payload_size_threshold=s.contents_over_kb * 1024),
        )
    key = s.api_key.get_secret_value() if s.api_key else None
    return await Client.connect(
        s.url.get_secret_value(),
        namespace=s.namespace,
        api_key=key,
        tls=bool(key) or s.tls,
        plugins=plugins,
        **more,
    )


class TemporalQueue:
    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings

    async def start(self) -> None:
        self._client = await connect(self._s)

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
