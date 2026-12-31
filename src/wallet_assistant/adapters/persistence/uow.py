"""SQL unit of work with one generic repository for every entity."""

from __future__ import annotations

import dataclasses
import operator
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from datetime import datetime
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from wallet_assistant.adapters.persistence import tables as t
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.domain import models as m
from wallet_assistant.domain.errors import Conflict

_OPS = {"lt": operator.lt, "gt": operator.gt, "gte": operator.ge, "ne": operator.ne}
_ENUMS: dict[tuple[type, str], type[StrEnum]] = {
    (m.Run, "status"): m.RunStatus,
    (m.Approval, "status"): m.ApprovalStatus,
}


class SqlRepository[T]:
    def __init__(self, conn: AsyncConnection, table: sa.Table, entity: type[T], cipher: Cipher) -> None:
        self._conn, self._table, self._entity, self._cipher = conn, table, entity, cipher
        self._names = [f.name for f in dataclasses.fields(entity)]  # type: ignore[arg-type]
        self._encrypted = {c.name for c in table.c if c.info.get("encrypted")}
        self._sealed = {c.name for c in table.c if c.info.get("sealed")}

    def _dump(self, values: dict[str, Any]) -> dict[str, Any]:
        return {
            k: self._cipher.encrypt(v)
            if v is not None and (k in self._encrypted or (k in self._sealed and self._cipher.seals_sources))
            else v
            for k, v in values.items()
        }

    def _load(self, row: Any) -> T:
        values = {k: row[k] for k in self._names}
        for k in self._encrypted:
            if values[k] is not None:
                values[k] = self._cipher.decrypt(values[k])
        for k in self._sealed:
            if isinstance(values[k], str):
                values[k] = self._cipher.decrypt(values[k])
        for (entity, name), enum in _ENUMS.items():
            if entity is self._entity:
                values[name] = enum(values[name])
        return self._entity(**values)

    def _where(self, filters: dict[str, Any]) -> list[Any]:
        out = []
        for key, value in filters.items():
            name, _, op = key.partition("__")
            column = self._table.c[name]
            if op == "ne" and value is None:
                out.append(column.is_not(None))
            elif op:
                out.append(_OPS[op](column, value))
            elif value is None:
                out.append(column.is_(None))
            elif isinstance(value, list | tuple):
                out.append(column.in_(value))
            else:
                out.append(column == value)
        return out

    async def add(self, entity: T) -> T:
        values = {name: getattr(entity, name) for name in self._names}
        try:
            await self._conn.execute(self._table.insert().values(self._dump(values)))
        except IntegrityError as e:
            raise Conflict(_conflict_message(e)) from e
        return entity

    async def get(self, id: str, **where: Any) -> T | None:
        query = sa.select(self._table).where(self._table.c.id == id, *self._where(where))
        row = (await self._conn.execute(query)).mappings().first()
        return self._load(row) if row else None

    async def find(
        self,
        *,
        limit: int = 100,
        after: tuple[datetime, str] | None = None,
        ascending: bool = False,
        order_by: str = "created_at",
        offset: int = 0,
        **where: Any,
    ) -> list[T]:
        order, id_ = self._table.c[order_by], self._table.c.id
        query = sa.select(self._table).where(*self._where(where)).limit(limit).offset(offset)
        if after:
            place = sa.tuple_(order, id_)
            query = query.where(place > after if ascending else place < after)
        query = query.order_by(order, id_) if ascending else query.order_by(order.desc(), id_.desc())
        return [self._load(r) for r in (await self._conn.execute(query)).mappings()]

    async def count(self, **where: Any) -> int:
        return (
            await self._conn.execute(
                sa.select(sa.func.count()).select_from(self._table).where(*self._where(where))
            )
        ).scalar_one()

    def loaded(self, rows: Iterable[Any]) -> list[T]:
        return [self._load(r) for r in rows]

    async def cas(self, id: str, expect: dict[str, Any], **changes: Any) -> T | None:
        query = (
            self._table.update()
            .where(self._table.c.id == id, *self._where(expect))
            .values(self._dump(changes))
            .returning(self._table)
        )
        try:
            row = (await self._conn.execute(query)).mappings().first()
        except IntegrityError as e:
            raise Conflict(_conflict_message(e)) from e
        return self._load(row) if row else None

    async def delete(self, **where: Any) -> int:
        if not where:
            raise ValueError("refusing to delete without a filter")
        return (await self._conn.execute(self._table.delete().where(*self._where(where)))).rowcount


def _conflict_message(e: IntegrityError) -> str:
    name = getattr(getattr(e.orig, "diag", None), "constraint_name", None)
    if name == "uq_runs_one_active_per_thread" or "UNIQUE constraint failed: runs.thread_id" in str(e.orig):
        return "the thread already has an active run"
    return "the change conflicts with existing data"


class SqlUnitOfWork:
    def __init__(self, conn: AsyncConnection, cipher: Cipher) -> None:
        def repo[E](table: sa.Table, entity: type[E]) -> SqlRepository[E]:
            return SqlRepository(conn, table, entity, cipher)

        self._conn, self._cipher = conn, cipher
        self.agents = repo(t.agents, m.Agent)
        self.agent_versions = repo(t.agent_versions, m.AgentVersion)
        self.threads = repo(t.threads, m.Thread)
        self.runs = repo(t.runs, m.Run)
        self.approvals = repo(t.approvals, m.Approval)
        self.tool_executions = repo(t.tool_executions, m.ToolExecution)
        self.flows = repo(t.flows, m.FlowRun)
        self.flow_proposals = repo(t.flow_proposals, m.FlowProposal)
        self.outbox = repo(t.outbox, m.OutboxMessage)
        self.api_keys = repo(t.api_keys, m.ApiKey)
        self.audit_logs = repo(t.audit_logs, m.AuditLog)
        self.memories = repo(t.memories, m.Memory)
        self.memory_off = repo(t.memory_off, m.MemoryOff)
        self.audit_copied = repo(t.audit_copied, m.AuditCopied)
        self.run_vectors = repo(t.run_vectors, m.RunVector)
        self.spent_tokens = repo(t.spent_tokens, m.SpentTokens)
        self.images = repo(t.images, m.Image)
        self.artifacts = repo(t.artifacts, m.Artifact)
        self.skill_proposals = repo(t.skill_proposals, m.SkillProposal)
        self.feedback = repo(t.feedback, m.Feedback)
        self.knowledge_bases = repo(t.knowledge_bases, m.KnowledgeBase)
        self.files = repo(t.files, m.StoredFile)
        self.documents = repo(t.documents, m.Document)
        self.source_states = repo(t.source_states, m.SourceState)
        self.webhooks = repo(t.webhooks, m.Webhook)
        self.webhook_deliveries = repo(t.webhook_deliveries, m.WebhookDelivery)
        self.idempotency = repo(t.idempotency_keys, m.IdempotencyRecord)
        self.conversation_messages = repo(t.conversation_messages, m.ConversationMessage)
        self.live_config = repo(t.live_config, m.LiveVersion)
        self.schedules = repo(t.schedules, m.Schedule)
        self.credentials = repo(t.credentials, m.Credential)

    async def commit(self) -> None:
        await self._conn.commit()

    async def lock(self, name: str) -> None:
        if self._conn.dialect.name == "sqlite":
            return  # a transaction has the database to itself
        await self._conn.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": name}
        )

    async def take_outbox(self, limit: int) -> list[m.OutboxMessage]:
        query = (
            sa.select(t.outbox).order_by(t.outbox.c.created_at).limit(limit).with_for_update(skip_locked=True)
        )
        return [m.OutboxMessage(**r) for r in (await self._conn.execute(query)).mappings()]

    async def runs_without_vector(self, model: str, limit: int) -> list[m.Run]:
        r, v = t.runs.c, t.run_vectors.c
        has = sa.exists().where(v.run_id == r.id, v.model == model)
        off = sa.exists().where(t.memory_off.c.id == r.user_id)
        query = (
            sa.select(t.runs)
            .where(r.status == m.RunStatus.SUCCEEDED, ~r.ephemeral, ~has, ~off)
            .order_by(r.created_at.desc())
            .limit(limit)
        )
        return self.runs.loaded((await self._conn.execute(query)).mappings())

    async def last_audit(self, chain: int) -> m.AuditLog | None:
        found = await self.audit_logs.find(limit=1, order_by="seq", chain=chain)
        return found[0] if found else None

    async def audit_chains(self) -> list[int]:
        return sorted((await self._conn.execute(sa.select(t.audit_logs.c.chain).distinct())).scalars())

    async def newest_live(self) -> dict[str, int]:
        c = t.live_config.c
        rows = await self._conn.execute(sa.select(c.name, sa.func.max(c.version)).group_by(c.name))
        return {row[0]: row[1] for row in rows}

    async def tokens_since(self, user_id: str, since: datetime) -> int:
        c = t.runs.c
        given, written = (
            sa.func.coalesce(c.usage[key].as_integer(), 0) for key in ("input_tokens", "output_tokens")
        )
        used = given + written
        aside = sa.and_(
            c.finished_at.is_(None), c.token_limit > used
        )  # not used yet, but nobody else may have it
        counted = sa.case((aside, c.token_limit), else_=used)
        query = sa.select(sa.func.coalesce(sa.func.sum(counted), 0)).where(
            c.user_id == user_id, c.created_at >= since
        )
        d = t.spent_tokens.c
        deleted = sa.select(sa.func.coalesce(sa.func.sum(d.tokens), 0)).where(
            d.user_id == user_id, d.created_at >= since
        )
        return int((await self._conn.execute(query)).scalar_one()) + int(
            (await self._conn.execute(deleted)).scalar_one()
        )

    async def usage(self, since: datetime, until: datetime) -> list[dict[str, Any]]:
        c = t.runs.c
        sqlite = self._conn.dialect.name == "sqlite"
        midnight = (
            sa.func.strftime("%Y-%m-%d 00:00:00.000000", c.created_at)
            if sqlite
            else sa.func.date_trunc("day", c.created_at, "UTC")
        )
        day = sa.type_coerce(midnight, t.TS).label("day")

        def total(key: str) -> Any:
            return sa.cast(sa.func.coalesce(sa.func.sum(c.usage[key].as_integer()), 0), sa.BigInteger).label(
                key
            )

        query = (
            sa.select(
                day,
                c.agent_id,
                c.status,
                sa.func.count().label("runs"),
                total("input_tokens"),
                total("output_tokens"),
            )
            .where(c.created_at >= since, c.created_at < until)
            .group_by(day, c.agent_id, c.status)
            .order_by(day)
        )
        return [dict(r) for r in (await self._conn.execute(query)).mappings()]


def uow_factory(engine: AsyncEngine, cipher: Cipher) -> Any:
    @asynccontextmanager
    async def open_uow() -> AsyncGenerator[SqlUnitOfWork]:
        async with engine.connect() as conn:
            yield SqlUnitOfWork(conn, cipher)

    return open_uow
