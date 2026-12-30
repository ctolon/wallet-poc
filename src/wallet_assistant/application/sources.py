"""Keeps knowledge bases in step with the places that documents come from."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import timedelta
from fnmatch import fnmatchcase
from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.knowledge import KnowledgeService
from wallet_assistant.application.ports import DocumentSource, RemoteFile, UowFactory
from wallet_assistant.domain.errors import AgentburstError, Conflict, NotFound
from wallet_assistant.domain.models import (
    Document,
    KnowledgeBase,
    OutboxMessage,
    Principal,
    SourceState,
    new_id,
    now,
)

log = logging.getLogger(__name__)
SYNC_JOB = "source.sync"
LEASE = timedelta(minutes=5)
PROBLEMS = 20


class SourceService:
    """Sources are in the settings, their state is in the database. The name of a source connects the two."""

    def __init__(
        self,
        uow: UowFactory,
        knowledge: KnowledgeService,
        audit: Audit,
        settings: Callable[[], dict[str, Any]],
        connect: Callable[[Any], DocumentSource],
    ) -> None:
        self._uow, self._knowledge, self._audit, self._settings, self._connect = (
            uow,
            knowledge,
            audit,
            settings,
            connect,
        )
        self._owner = new_id()

    async def list(self) -> list[SourceState]:
        async with self._uow() as uow:
            known = {s.id: s for s in await uow.source_states.find(limit=1000)}
        return [known.get(name) or SourceState(name) for name in sorted({*self._settings(), *known})]

    async def sync_now(self, principal: Principal, name: str) -> SourceState:
        if name not in self._settings():
            raise NotFound("there is no such document source in the settings")
        async with self._uow() as uow:
            state = await self._state(uow, name)
            if state.status in ("queued", "running") and state.lease_until and state.lease_until > now():
                raise Conflict("this source is being synced already")
            queued = await self._queue(uow, state)
            if not queued:
                raise Conflict("this source is being synced already")
            await self._audit.record(uow, principal.subject, "source.sync_requested", f"source:{name}")
            await uow.commit()
        return queued

    async def start_due(self) -> int:
        """Queue every source whose time has come, and those whose worker died."""
        started = 0
        for name, s in self._settings().items():
            async with self._uow() as uow:
                state = await self._state(uow, name)
                if state.status in ("queued", "running"):
                    due = state.lease_until is None or state.lease_until < now()
                else:
                    due = s.every_minutes > 0 and (
                        state.last_sync_at is None
                        or state.last_sync_at + timedelta(minutes=s.every_minutes) <= now()
                    )
                if due and await self._queue(uow, state):
                    started += 1
                await uow.commit()
        return started

    @staticmethod
    async def _state(uow: Any, name: str) -> SourceState:
        await uow.lock(f"source:{name}")
        return await uow.source_states.get(name) or await uow.source_states.add(SourceState(name))

    @staticmethod
    async def _queue(uow: Any, state: SourceState) -> SourceState | None:
        queued = await uow.source_states.cas(
            state.id,
            {"status": state.status, "lease_until": state.lease_until},
            status="queued",
            lease_owner=None,
            lease_until=now() + LEASE,
        )
        if queued:
            await uow.outbox.add(OutboxMessage(SYNC_JOB, state.id))
        return queued

    # --- the job ---

    async def claim(self, name: str) -> SourceState | None:
        async with self._uow() as uow:
            claimed = await uow.source_states.cas(
                name,
                {"status": "queued"},
                status="running",
                lease_owner=self._owner,
                lease_until=now() + LEASE,
            )
            await uow.commit()
        return claimed

    async def sync(self, state: SourceState) -> None:
        async def hold() -> None:
            while True:
                await asyncio.sleep(LEASE.total_seconds() / 5)
                with suppress(Exception):  # a database that is away for a moment
                    async with self._uow() as uow:
                        await uow.source_states.cas(
                            state.id,
                            {"status": "running", "lease_owner": self._owner},
                            lease_until=now() + LEASE,
                        )
                        await uow.commit()

        counts: dict[str, int] = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "skipped": 0}
        problems, error = list[str](), None
        holding = asyncio.create_task(hold())
        try:
            if s := self._settings().get(state.id):
                await self._compare(state.id, s, counts, problems)
            else:
                error = "the source is no longer in the settings"
        except Exception as e:
            log.warning("a document source could not be synced", extra={"source": state.id}, exc_info=e)
            error = (
                e.message
                if isinstance(e, AgentburstError)
                else str(e)[:300]
                if isinstance(e, RuntimeError)
                else type(e).__name__
            )
        finally:
            holding.cancel()
        async with self._uow() as uow:
            await uow.source_states.cas(
                state.id, {"status": "running", "lease_owner": self._owner}, status="failed" if error else "ready", error=error, last_sync_at=now(),
                counts=counts, problems=problems[:PROBLEMS], lease_owner=None, lease_until=None,
            )  # fmt: skip
            if counts["added"] or counts["updated"] or counts["removed"]:
                await self._audit.record(uow, "worker", "source.synced", f"source:{state.id}", **counts)
            await uow.commit()

    async def _compare(self, name: str, s: Any, counts: dict[str, int], problems: list[str]) -> None:
        kb = await self._target(name, s.knowledge_base)
        source = self._connect(s)
        try:
            found = {f.path: f for f in await source.files() if _wanted(f.path, s.include, s.exclude)}
            known = {d.path: d for d in await self._knowledge.of_source(name)}
            if known and not found:
                raise RuntimeError(
                    "the source is empty, which looks like a mistake there; nothing was deleted"
                )
            for path, file in sorted(found.items()):
                old = known.get(path)
                if (
                    old
                    and old.knowledge_base_id == kb.id
                    and (old.version == file.version or old.status == "running")
                ):
                    counts["unchanged"] += 1  # one that is being indexed gets its turn next time
                    if (old.metadata, old.allowed_groups) != (
                        s.metadata,
                        s.allowed_groups,
                    ):  # the settings have changed
                        await self._knowledge.describe(old, s.metadata, s.allowed_groups)
                    continue
                try:
                    await self._take(name, s, kb, source, file, old)
                    counts["updated" if old else "added"] += 1
                except (AgentburstError, RuntimeError, OSError) as e:
                    counts["skipped"] += 1
                    problems.append(
                        f"{path}: {e.message if isinstance(e, AgentburstError) else str(e)[:200]}"
                    )
                except Exception as e:  # one bad file does not stop the others
                    log.warning(
                        "a document could not be read", extra={"source": name, "path": path}, exc_info=e
                    )
                    counts["skipped"] += 1
                    problems.append(f"{path}: {type(e).__name__}")
            for path in known.keys() - found.keys():
                await self._knowledge.remove(known[path])
                counts["removed"] += 1
        finally:
            await source.close()

    async def _take(
        self,
        name: str,
        s: Any,
        kb: KnowledgeBase,
        source: DocumentSource,
        file: RemoteFile,
        old: Document | None,
    ) -> None:
        self._knowledge.check_type(file.path)
        if file.size is not None:
            self._knowledge.check_size(file.size)
        stored = await self._knowledge.store(
            "institution", file.path.rsplit("/", 1)[-1], await source.read(file)
        )
        if old and old.knowledge_base_id != kb.id:  # the settings name another knowledge base now
            await self._knowledge.remove(old)
            old = None
        await self._knowledge.put(
            kb.id,
            stored,
            name=file.path,
            source=name,
            version=file.version,
            old=old,
            metadata=s.metadata,
            allowed_groups=s.allowed_groups,
        )

    async def _target(self, source: str, name: str) -> KnowledgeBase:
        """By name; the oldest one when several have it."""
        async with self._uow() as uow:
            await uow.lock(f"knowledge_base:{name}")
            if found := await uow.knowledge_bases.find(limit=1, ascending=True, name=name):
                kb = found[0]
            else:
                kb = await uow.knowledge_bases.add(
                    KnowledgeBase(name, f"Kept in step with the source {source}")
                )
            await uow.source_states.cas(source, {}, knowledge_base_id=kb.id)
            await uow.commit()
        return kb


def _wanted(path: str, include: list[str], exclude: list[str]) -> bool:
    """Shell patterns over the whole path, where `*` also crosses folders: `*.pdf`, `contracts/*`."""
    return (not include or any(fnmatchcase(path, p) for p in include)) and not any(
        fnmatchcase(path, p) for p in exclude
    )
