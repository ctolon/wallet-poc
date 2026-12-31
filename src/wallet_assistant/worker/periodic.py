"""Work that repeats. Add your own to `periodic`; `worker.jobs` in the configuration changes when each one runs."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from croniter import croniter

from wallet_assistant.bootstrap import Container
from wallet_assistant.domain.models import now

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Periodic:
    name: str
    run: Callable[[], Awaitable[Any]]
    every: float | str
    """Seconds, or a cron expression in UTC."""


def periodic(c: Container) -> list[Periodic]:
    """Several processes may run these at the same time, so each step must claim what it works on in the database."""

    async def recovery() -> None:
        """Takes over work whose process died."""
        await c.runs.recover()
        await c.knowledge.recover()
        await c.webhooks.recover()

    async def cleanup() -> None:
        async with c.uow() as uow:
            await uow.idempotency.delete(created_at__lt=now() - timedelta(hours=24))
            await uow.credentials.delete(expires_at__lt=now())
            await uow.spent_tokens.delete(created_at__lt=now() - timedelta(hours=24))
            await uow.webhook_deliveries.delete(
                status=["delivered", "failed"], created_at__lt=now() - timedelta(days=30)
            )
            await uow.commit()
        await c.images.cleanup()
        if c.workflows:
            await c.workflows.purge(now() - timedelta(days=c.settings.queue.contents_days))

    async def audit_copy() -> None:
        if c.audit_sink:
            await c.audit.copy(c.uow, c.audit_sink, c.settings.audit.copy_to.batch)

    async def index() -> None:
        try:
            if c.recall:
                await c.recall.index()
        except Exception as e:  # the next round tries again; until then these answers are found by words
            log.warning("finished answers could not be embedded: %s", type(e).__name__)

    async def jobs() -> None:
        """For autoscaling: what waits and what runs, so that nobody removes a worker that is busy."""
        async with c.uow() as uow:
            open_ = ["queued", "running"]
            counts = {
                "run.execute": await uow.runs.count(status=open_),
                "webhook.deliver": await uow.webhook_deliveries.count(status=open_),
            }
            counts["document.index"] = await uow.documents.count(status=open_)
        for kind, count in counts.items():
            c.telemetry.jobs_unfinished(kind, count)

    async def retention() -> None:
        s = c.runtime.settings.retention
        days = s.conversation_days
        while days and await c.threads.purge(now() - timedelta(days=days)):
            pass
        async with c.uow() as uow:
            for kind, days in s.note_days.items():
                await uow.memories.delete(kind=kind, created_at__lt=now() - timedelta(days=days))
            await uow.commit()
        if s.memory_file_days:
            await c.runtime.purge_files(now() - timedelta(days=s.memory_file_days))
        while await c.flows.purge(now() - timedelta(days=s.flow_state_days)):
            pass

    return [
        Periodic("recovery", recovery, max(c.settings.runs.lease_seconds / 3, 1)),
        Periodic("reconciliation", c.actions.reconcile, 60),
        *([Periodic("held_flows", c.flows.count_held, 60)] if c.settings.features.graph_flows else []),
        *([Periodic("document_sources", c.sources.start_due, 15)] if c.settings.features.rag else []),
        Periodic("schedules", c.schedules.start_due, 5),
        *(
            [Periodic("conversation_messages", c.messages.deliver_all, 5)]
            if c.settings.features.conversation_messages
            else []
        ),
        *([Periodic("conversation_vectors", index, 15)] if c.recall else []),
        Periodic("jobs", jobs, 15),
        Periodic("retention", retention, 3600),
        Periodic("cleanup", cleanup, 3600),
        *([Periodic("audit_copy", audit_copy, 10)] if c.audit_sink else []),
    ]


_WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _trigger(every: float | str) -> Any:
    if not isinstance(every, str):
        return IntervalTrigger(seconds=every)  # type: ignore[arg-type]  # fractions work
    fields = every.split()
    if (
        len(fields) == 5 and fields[4] != "*"
    ):  # APScheduler counts weekdays from Monday, cron from Sunday; names mean the same to both
        days = croniter.expand(every)[0][4]
        fields[4] = "*" if "*" in days else ",".join(_WEEKDAYS[int(d) % 7] for d in days)
    return CronTrigger.from_crontab(" ".join(fields), timezone=UTC)


def scheduler(jobs: list[Periodic], times: dict[str, float | str]) -> AsyncIOScheduler:
    """Not started yet. A step that is still running is not started a second time, and missed times are made up for once."""
    if unknown := set(times) - {j.name for j in jobs}:
        raise ValueError(
            f"worker.jobs names unknown jobs: {', '.join(sorted(unknown))}; there are: {', '.join(j.name for j in jobs)}"
        )
    out = AsyncIOScheduler(
        timezone=UTC, job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": None}
    )
    for j in jobs:
        every = times.get(j.name, j.every)
        first: dict[str, Any] = {} if isinstance(every, str) else {"next_run_time": datetime.now(UTC)}
        out.add_job(j.run, _trigger(every), id=j.name, name=j.name, **first)
    return out
