from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter

from wallet_assistant.api.deps import C, IdempotentRoute, Paged, require
from wallet_assistant.api.schemas import Page, ScheduleCreate, ScheduleOut, SchedulePatch
from wallet_assistant.domain.models import Principal, Schedule, Scope

router = APIRouter(prefix="/v1/schedules", tags=["schedules"], route_class=IdempotentRoute)
Chat = Annotated[Principal, require(Scope.CHAT)]


def view(s: Schedule) -> dict[str, Any]:
    return {f: getattr(s, f) for f in ScheduleOut.model_fields}


@router.post("", response_model=ScheduleOut, status_code=201)
async def create(body: ScheduleCreate, c: C, p: Chat) -> dict[str, Any]:
    """Every time starts a new conversation. A run that needs an approval waits for the user as usual."""
    return view(await c.schedules.create(p, body.agent, body.cron, body.timezone, body.input, body.at))


@router.get("", response_model=Page[ScheduleOut])
async def list_schedules(c: C, p: Chat, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.schedules.list(p, page.limit, page.after), view)


@router.patch("/{schedule_id}", response_model=ScheduleOut)
async def switch(schedule_id: str, body: SchedulePatch, c: C, p: Chat) -> dict[str, Any]:
    return view(await c.schedules.switch(p, schedule_id, body.enabled))


@router.delete("/{schedule_id}", status_code=204)
async def delete(schedule_id: str, c: C, p: Chat) -> None:
    await c.schedules.delete(p, schedule_id)
