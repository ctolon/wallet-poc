"""Saved agent steps. Content is encrypted like every other text of a user."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.dialect import insert
from wallet_assistant.adapters.persistence.tables import checkpoints, subagent_states
from wallet_assistant.domain.models import new_id, now


@dataclass(frozen=True)
class Checkpoint:
    id: str
    created_at: datetime
    run_id: str
    messages: list[Any]
    pending: Any
    """The approvals the step waits for, as the agent library describes them."""


class CheckpointStore:
    """Steps of a conversation. `scope` is empty for the conversation itself, or the call that started a subagent."""

    def __init__(self, engine: AsyncEngine, cipher: Cipher) -> None:
        self._engine, self._cipher = engine, cipher

    async def save(
        self, thread_id: str, run_id: str, messages: list[Any], pending: Any = None, scope: str = ""
    ) -> None:
        values: dict[str, Any] = {
            "id": new_id(), "created_at": now(), "thread_id": thread_id, "run_id": run_id, "scope": scope,
            "content": self._cipher.encrypt({"messages": messages, "pending": pending}),
        }  # fmt: skip
        if self._engine.dialect.name == "sqlite":  # it numbers only primary keys by itself
            values["seq"] = sa.select(
                sa.func.coalesce(sa.func.max(checkpoints.c.seq), 0) + 1
            ).scalar_subquery()
        async with self._engine.begin() as c:
            await c.execute(sa.insert(checkpoints).values(values))

    async def latest(self, thread_id: str, scope: str = "", run_id: str | None = None) -> Checkpoint | None:
        found = await self.list(thread_id, 1, scope, run_id)
        return found[0] if found else None

    async def list(
        self, thread_id: str, limit: int, scope: str = "", run_id: str | None = None
    ) -> list[Checkpoint]:
        """Newest first."""
        t = checkpoints.c
        query = sa.select(checkpoints).where(t.thread_id == thread_id, t.scope == scope)
        if run_id:
            query = query.where(t.run_id == run_id)
        async with self._engine.connect() as c:
            rows = (await c.execute(query.order_by(t.seq.desc()).limit(limit))).all()
        return [Checkpoint(r.id, r.created_at, r.run_id, **self._cipher.decrypt(r.content)) for r in rows]

    async def runs(self, thread_id: str) -> list[str]:  # type: ignore[valid-type]
        """Ids of the runs that left a step, oldest first."""
        t = checkpoints.c
        query = sa.select(t.run_id).where(t.thread_id == thread_id, t.scope == "").group_by(t.run_id)
        async with self._engine.connect() as c:
            return list((await c.execute(query.order_by(sa.func.min(t.seq)))).scalars())

    async def save_state(self, thread_id: str, state_id: str, state: str) -> None:
        values = {
            "id": state_id, "created_at": now(), "thread_id": thread_id, "content": self._cipher.encrypt(state)
        }  # fmt: skip
        query = insert(self._engine, subagent_states).values(values)
        async with self._engine.begin() as c:
            await c.execute(query.on_conflict_do_update(index_elements=["id"], set_=values))

    async def state(self, thread_id: str, state_id: str) -> str | None:
        t = subagent_states.c
        query = sa.select(t.content).where(t.id == state_id, t.thread_id == thread_id)
        async with self._engine.connect() as c:
            found = (await c.execute(query)).scalar()
        return self._cipher.decrypt(found) if found else None

    async def tidy(self, thread_id: str, run_id: str) -> None:
        """After a run: drop what only an unfinished one needs, and all but the last step of earlier runs.

        Every step holds the whole conversation, so keeping them all would grow with the square of its length.
        """
        t, of = checkpoints.c, checkpoints.alias()
        last = (
            sa.select(sa.func.max(of.c.seq))
            .where(of.c.thread_id == thread_id, of.c.scope == "")
            .group_by(of.c.run_id)
        )
        superseded = sa.and_(t.run_id != run_id, t.seq.not_in(last))
        async with self._engine.begin() as c:
            await c.execute(sa.delete(subagent_states).where(subagent_states.c.thread_id == thread_id))
            await c.execute(
                sa.delete(checkpoints).where(t.thread_id == thread_id, sa.or_(t.scope != "", superseded))
            )

    async def delete(self, thread_id: str) -> None:
        async with self._engine.begin() as c:
            for table in (subagent_states, checkpoints):
                await c.execute(sa.delete(table).where(table.c.thread_id == thread_id))
