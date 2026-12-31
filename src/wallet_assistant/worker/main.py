"""Background process: executes jobs, hands them to the queue and starts what repeats. `worker.roles` splits this up."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, get_args

from wallet_assistant.adapters.queue.by_role import ROLES
from wallet_assistant.application.knowledge import DOCUMENT_JOB
from wallet_assistant.application.ports import Job
from wallet_assistant.application.runs import RUN_JOB, WEBHOOK_JOB
from wallet_assistant.application.sources import SYNC_JOB
from wallet_assistant.bootstrap import Container, build
from wallet_assistant.config import Settings, get_settings
from wallet_assistant.config.settings import WorkerRole
from wallet_assistant.server import loop_factory
from wallet_assistant.summary import announce, dry_run
from wallet_assistant.worker.periodic import Periodic, periodic, scheduler

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, c: Container, roles: Sequence[str] | None = None) -> None:
        self._c, self._roles = c, roles or c.settings.worker.roles
        self._slots = asyncio.Semaphore(c.settings.runs.worker_concurrency)
        self._running: set[asyncio.Task[Any]] = set()
        # kind -> (take the lease, do the work)
        self._jobs: dict[str, tuple[Callable[[str], Awaitable[Any]], Callable[[Any], Awaitable[Any]]]] = {
            RUN_JOB: (c.runs.claim, c.runs.execute_claimed),
            DOCUMENT_JOB: (c.knowledge.claim, c.knowledge.index),
            SYNC_JOB: (c.sources.claim, c.sources.sync),
            WEBHOOK_JOB: (c.webhooks.claim, c.webhooks.deliver),
        }

    async def handle(self, job: Job) -> asyncio.Task[Any] | None:
        """Claim, then continue in the background. Once claimed the database lease, not the queue, tracks the job."""
        if job.kind not in self._jobs:
            raise ValueError(f"unknown job kind {job.kind}")
        claim, work = self._jobs[job.kind]
        await self._slots.acquire()
        try:
            claimed = await claim(job.ref_id)
        except BaseException:
            self._slots.release()
            self._c.telemetry.job_handled(job.kind, "error")
            raise
        if claimed is None:
            self._slots.release()
            self._c.telemetry.job_handled(job.kind, "duplicate")
            return None
        self._c.telemetry.job_handled(job.kind, "claimed")
        task: asyncio.Task[Any] = asyncio.ensure_future(work(claimed))  # type: ignore[assignment]
        self._running.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Future[Any]) -> None:
        self._running.discard(task)  # type: ignore[arg-type]
        self._slots.release()
        if not task.cancelled() and (e := task.exception()):
            log.error("job failed; it will be recovered when its lease ends", exc_info=e)

    async def publish_outbox(self) -> int:
        async with self._c.uow() as uow:
            batch = await uow.take_outbox(100)
            for message in batch:
                await self._c.queue.publish(Job(message.kind, message.ref_id, message.id))
            if batch:
                await uow.outbox.delete(id=[m.id for m in batch])
                await uow.commit()
        return len(batch)

    async def watch(self) -> None:
        for name, ping in self._c.health.items():
            try:
                async with asyncio.timeout(5):
                    await ping()
                up = True
            except Exception:
                up = False
            self._c.telemetry.dependency(name, up)

    async def _publish(self) -> None:
        while True:
            try:
                busy = await self.publish_outbox()
            except Exception:
                log.exception("publishing jobs failed, retrying")
                await asyncio.sleep(1)
                continue
            if not busy:
                await asyncio.sleep(0.2)

    async def _consume(self, role: str) -> None:
        while True:
            try:
                await self._c.queue.consume(role, self.handle)
            except Exception:
                log.exception("the queue consumer stopped, restarting")
                await asyncio.sleep(2)

    async def _think(self) -> None:
        while self._c.workflows:
            try:
                await self._c.workflows.consume()
            except Exception:
                log.exception("the worker for workflows stopped, restarting")
                await asyncio.sleep(2)

    async def run(self, stop: asyncio.Event) -> None:
        roles = self._roles or [*dict.fromkeys(ROLES.values()), "scheduler"]
        thinking: asyncio.Task[None] | None = None
        loops = [asyncio.create_task(self._consume(r)) for r in roles if r != "scheduler"]
        if self._c.workflows and "runs" in roles:
            thinking = asyncio.create_task(self._think())
        jobs = list[Periodic]()
        if "scheduler" in roles:
            loops.append(asyncio.create_task(self._publish()))
            jobs = [*periodic(self._c), Periodic("dependencies", self.watch, 15)]
        repeating = scheduler(jobs, self._c.settings.worker.jobs if jobs else {})
        repeating.start()
        await stop.wait()
        repeating.shutdown(wait=False)
        for t in loops:
            t.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        if self._running:
            await asyncio.wait(self._running, timeout=self._c.settings.runs.shutdown_seconds)
        if thinking:  # after the runs that wait for it
            thinking.cancel()
            await asyncio.gather(thinking, return_exceptions=True)
        for t in list(self._running):
            t.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)


async def main(settings: Settings) -> None:
    from wallet_assistant.adapters.telemetry.telemetry import configure_logging, serve_metrics

    configure_logging(settings.telemetry.log_level, settings.environment == "production")
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with build(settings) as container:
        serve_metrics(settings.telemetry.metrics_port)
        await announce(container)
        log.info("worker started")
        await Worker(container).run(stop)


def run() -> None:
    parser = argparse.ArgumentParser(prog="wallet-assistant-worker", description=__doc__)
    parser.add_argument(
        "roles", nargs="*", help="any of: " + ", ".join(get_args(WorkerRole)) + "; everything when omitted"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="say what would run, check every service, and stop"
    )
    args = parser.parse_args()
    if unknown := set(args.roles) - set(get_args(WorkerRole)):
        parser.error(f"unknown roles: {', '.join(sorted(unknown))}")
    settings = get_settings()
    if args.roles:
        settings = settings.model_copy(
            update={"worker": settings.worker.model_copy(update={"roles": args.roles})}
        )
    if args.dry_run:
        sys.exit(0 if asyncio.run(dry_run(settings)) else 1)
    asyncio.run(main(settings), loop_factory=loop_factory(settings.server))


if __name__ == "__main__":
    run()
