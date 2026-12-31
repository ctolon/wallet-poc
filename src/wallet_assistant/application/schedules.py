"""Runs that start by themselves at set times."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import CroniterError, croniter

from wallet_assistant.application.ports import UowFactory
from wallet_assistant.application.runs import RunService, find_agent, user_of
from wallet_assistant.domain.errors import AgentburstError, Conflict, NotFound, ValidationFailed
from wallet_assistant.domain.models import Principal, Schedule, Scope, now

log = logging.getLogger(__name__)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationFailed(f"unknown timezone '{name}'") from None


def next_time(cron: str, timezone: str, after: datetime) -> datetime:
    zone = _zone(timezone)
    if len(cron.split()) != 5:
        raise ValidationFailed("cron needs five fields: minute hour day month weekday")
    try:
        return croniter(cron, after.astimezone(zone)).get_next(datetime)
    except (CroniterError, ValueError, KeyError):
        raise ValidationFailed(f"'{cron}' is not a valid cron expression") from None


class ScheduleService:
    def __init__(
        self, uow: UowFactory, runs: RunService, max_per_user: Callable[[], int], days: Callable[[], int]
    ) -> None:
        self._uow, self._runs, self._max, self._days = uow, runs, max_per_user, days

    async def create(
        self,
        p: Principal,
        agent_ref: str,
        cron: str,
        timezone: str,
        text: str,
        at: datetime | None = None,
        id: str | None = None,
    ) -> Schedule:
        """At the times of `cron`, or once `at` a time. With an `id` that is there already nothing new is made."""
        user = user_of(p)
        if bool(cron) == bool(at):
            raise ValidationFailed("give either a cron expression or one time")
        if at and at.tzinfo is None:
            at = at.replace(tzinfo=_zone(timezone))
        if at and at <= now():
            raise ValidationFailed("this time has passed")
        first = at or next_time(cron, timezone, now())
        async with self._uow() as uow:
            agent = await find_agent(uow, agent_ref, p)
            await uow.lock(f"schedules:{user}")
            if id and (known := await uow.schedules.get(id, user_id=user)):
                return known
            most = self._max()
            if len(await uow.schedules.find(limit=most, user_id=user)) >= most:
                raise Conflict(f"a user can have at most {most} schedules")
            entry = Schedule(user, agent.id, cron, timezone, text, first, groups=p.member_of)
            if id:
                entry.id = id
            entry = await uow.schedules.add(entry)
            await uow.commit()
        return entry

    async def list(self, p: Principal, limit: int, after: Any = None) -> list[Schedule]:
        async with self._uow() as uow:
            return await uow.schedules.find(limit=limit, after=after, user_id=user_of(p))

    async def switch(self, p: Principal, schedule_id: str, enabled: bool) -> Schedule:
        async with self._uow() as uow:
            entry = await uow.schedules.get(schedule_id, user_id=user_of(p))
            if not entry:
                raise NotFound("schedule not found")
            changes: dict[str, Any] = {"enabled": enabled}
            if enabled:
                await find_agent(uow, entry.agent_id, p)
                if not entry.cron and entry.next_run_at <= now():
                    raise Conflict("its time has passed")
                following = next_time(entry.cron, entry.timezone, now()) if entry.cron else entry.next_run_at
                changes |= {
                    "next_run_at": following,
                    "confirmed_at": now(),
                    "groups": p.member_of,
                    "last_error": None,
                }
            changed = await uow.schedules.cas(schedule_id, {}, **changes)
            await uow.commit()
        if not changed:
            raise NotFound("schedule not found")
        return changed

    async def delete(self, p: Principal, schedule_id: str) -> None:
        async with self._uow() as uow:
            if not await uow.schedules.delete(id=schedule_id, user_id=user_of(p)):
                raise NotFound("schedule not found")
            await uow.commit()

    async def start_due(self) -> int:
        """Start what is due. Moving `next_run_at` on first makes sure that only one worker starts a run.

        Times missed while no worker was running are made up for once, not once per missed time.
        """
        started = 0
        async with self._uow() as uow:
            due = await uow.schedules.find(ascending=True, enabled=True, next_run_at__lt=now())
        days = self._days()
        for entry in due:
            if days and entry.confirmed_at < now() - timedelta(days=days):
                async with self._uow() as uow:
                    reason = f"stopped after {days} days; switch it on again to go on"
                    await uow.schedules.cas(
                        entry.id, {"confirmed_at": entry.confirmed_at}, enabled=False, last_error=reason
                    )
                    await uow.commit()
                continue
            async with self._uow() as uow:
                mine = await uow.schedules.cas(
                    entry.id,
                    {"enabled": True, "next_run_at": entry.next_run_at},
                    **(
                        {"next_run_at": next_time(entry.cron, entry.timezone, now())}
                        if entry.cron
                        else {"enabled": False}
                    ),
                )
                await uow.commit()
            if not mine:
                continue
            changes: dict[str, Any]
            who = Principal(
                f"schedule:{entry.id}",
                "schedule",
                frozenset({Scope.CHAT}),
                entry.user_id,
                groups=frozenset(entry.groups),
            )
            try:
                message = {"role": "user", "content": entry.input}
                metadata = {"schedule_id": entry.id}
                run = await self._runs.create(who, entry.agent_id, [message], metadata=metadata, enqueue=True)
                changes = {"last_run_id": run.id, "last_error": None}
                started += 1
            except AgentburstError as e:
                changes = {"last_error": e.message}
                if isinstance(e, NotFound):  # the agent is gone
                    changes["enabled"] = False
                log.warning(
                    "a scheduled run could not start", extra={"schedule_id": entry.id, "reason": e.code}
                )
            async with self._uow() as uow:
                await uow.schedules.cas(entry.id, {}, **changes)
                await uow.commit()
        return started
