from __future__ import annotations

import asyncio
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.persistence.tables import queue_jobs as q
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings
from wallet_assistant.domain.models import now


class PostgresQueue:
    """SKIP LOCKED queue. A taken job is hidden for a while; if its worker dies it becomes visible again."""

    hidden_for = timedelta(seconds=30)

    def __init__(self, settings: QueueSettings, engine: AsyncEngine) -> None:
        self._s, self._engine = settings, engine

    async def start(self) -> None: ...
    async def close(self) -> None: ...

    async def ping(self) -> None:
        async with self._engine.connect() as c:
            await c.execute(sa.text("SELECT 1"))

    async def publish(self, job: Job) -> None:
        from sqlalchemy.dialects.postgresql import insert

        values = {
            "id": job.id,
            "topic": self._s.topic,
            "kind": job.kind,
            "ref_id": job.ref_id,
            "created_at": now(),
            "visible_at": now(),
        }
        async with self._engine.begin() as c:
            await c.execute(insert(q).values(values).on_conflict_do_nothing())

    async def _take(self) -> sa.RowMapping | None:
        ready = (
            sa.select(q.c.id)
            .where(q.c.topic == self._s.topic, ~q.c.dead, q.c.visible_at <= sa.func.now())
            .order_by(q.c.visible_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        update = (
            q.update()
            .where(q.c.id == ready)
            .values(visible_at=sa.func.now() + self.hidden_for, deliveries=q.c.deliveries + 1)
            .returning(q)
        )
        async with self._engine.begin() as c:
            return (await c.execute(update)).mappings().first()

    async def consume(self, handler: JobHandler) -> None:
        while True:
            row = await self._take()
            if row is None:
                await asyncio.sleep(0.2)
                continue
            mine = (q.c.id == row["id"]) & (q.c.deliveries == row["deliveries"])
            try:
                await handler(Job(row["kind"], row["ref_id"], row["id"]))
                done = q.delete().where(mine)
            except Exception:
                dead = row["deliveries"] >= self._s.max_deliveries
                done = (
                    q.update()
                    .where(mine)
                    .values(
                        dead=dead,
                        visible_at=sa.func.now() + timedelta(seconds=min(2 ** row["deliveries"], 30)),
                    )
                )
            async with self._engine.begin() as c:
                await c.execute(done)
