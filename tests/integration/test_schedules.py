"""Runs that start by themselves."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import Client, running
from tests.integration.test_api import make_agent
from wallet_assistant.application.schedules import next_time
from wallet_assistant.domain.errors import ValidationFailed
from wallet_assistant.domain.models import now

DAILY = {"agent": "assistant", "cron": "0 9 * * *", "timezone": "Europe/Istanbul", "input": "good morning"}


async def make_due(api: Client, schedule_id: str) -> None:
    async with api.c.uow() as uow:
        await uow.schedules.cas(schedule_id, {}, next_run_at=now() - timedelta(days=3))
        await uow.commit()


def test_times_follow_the_timezone() -> None:
    zone = ZoneInfo("America/New_York")
    before_change = datetime(2026, 3, 7, 12, tzinfo=zone)  # clocks go forward on 8 March
    first = next_time("0 9 * * *", "America/New_York", before_change)
    assert (first.day, first.hour, first.utcoffset()) == (8, 9, timedelta(hours=-4))
    friday = datetime(2026, 1, 2, 12, tzinfo=ZoneInfo("UTC"))
    for days in ("1-5", "MON-FRI", "mon-fri"):  # as everywhere: Monday is 1
        assert next_time(f"0 9 * * {days}", "UTC", friday).day == 5
    for cron, timezone in (
        ("* * *", "UTC"),
        ("61 * * * *", "UTC"),
        ("@daily", "UTC"),
        ("0 9 * * *", "Mars/Base"),
    ):
        with pytest.raises(ValidationFailed):
            next_time(cron, timezone, now())


async def test_a_due_schedule_runs_once_for_its_user(make_settings: Any, user: str) -> None:
    async with running(make_settings(), worker=False) as api:
        h = api.as_(user)
        made = (await api.http.post("/v1/schedules", headers=h, json=DAILY)).json()
        assert datetime.fromisoformat(made["next_run_at"]) > now()
        assert await api.c.schedules.start_due() == 0
        await make_due(api, made["id"])
        # Three days were missed and several workers look at the same time: still one run.
        assert sum(await asyncio.gather(*(api.c.schedules.start_due() for _ in range(5)))) == 1
        [run] = (await api.http.get("/v1/runs", headers=h)).json()["data"]
        await api.c.runs.execute(run["id"])
        done = await api.until(h, run["id"], "succeeded")
        assert done["output"] == "Echo: good morning"
        [entry] = (await api.http.get("/v1/schedules", headers=h)).json()["data"]
        assert entry["last_run_id"] == run["id"] and datetime.fromisoformat(entry["next_run_at"]) > now()


async def test_a_schedule_stops_until_its_user_confirms_it(make_settings: Any, user: str) -> None:
    async with running(make_settings(agents={"schedule_days": 30}), worker=False) as api:
        h = api.as_(user)
        made = (await api.http.post("/v1/schedules", headers=h, json=DAILY)).json()
        async with api.c.uow() as uow:
            await uow.schedules.cas(made["id"], {}, confirmed_at=now() - timedelta(days=31), groups=["left"])
            await uow.commit()
        await make_due(api, made["id"])
        assert await api.c.schedules.start_due() == 0
        [entry] = (await api.http.get("/v1/schedules", headers=h)).json()["data"]
        assert entry["enabled"] is False and "30 days" in entry["last_error"]
        await api.http.patch(f"/v1/schedules/{made['id']}", headers=h, json={"enabled": True})
        async with api.c.uow() as uow:
            assert (await uow.schedules.get(made["id"])).groups == []  # those of today
        await make_due(api, made["id"])
        assert await api.c.schedules.start_due() == 1


async def test_schedules_are_private_and_can_be_paused(api: Client, user: str) -> None:
    h, other = api.as_(user), api.as_("someone-else")
    made = (await api.http.post("/v1/schedules", headers=h, json=DAILY)).json()
    url = f"/v1/schedules/{made['id']}"
    assert (await api.http.get("/v1/schedules", headers=other)).json()["data"] == []
    assert (await api.http.patch(url, headers=other, json={"enabled": False})).status_code == 404
    assert (await api.http.delete(url, headers=other)).status_code == 404
    assert (await api.http.patch(url, headers=h, json={"enabled": False})).json()["enabled"] is False
    await make_due(api, made["id"])
    await api.c.schedules.start_due()
    assert (await api.http.get("/v1/runs", headers=h)).json()["data"] == []
    assert (await api.http.post("/v1/schedules", headers=h, json={**DAILY, "cron": "x"})).status_code == 422
    assert (await api.http.post("/v1/schedules", headers=h, json={**DAILY, "agent": "no"})).status_code == 404
    assert (await api.http.post("/v1/privacy/export", headers=h)).json()["schedules"][0][
        "cron"
    ] == "0 9 * * *"
    await api.http.post("/v1/privacy/erase", headers=h)
    assert (await api.http.get("/v1/schedules", headers=h)).json()["data"] == []


async def test_a_schedule_of_a_deleted_agent_stops(make_settings: Any, user: str) -> None:
    async with running(make_settings(), worker=False) as api:
        body = {"slug": f"s-{user}", "name": "s", "config": {"system_prompt": "x"}}
        agent = (await api.http.post("/v1/agents", headers=api.admin, json=body)).json()
        h = api.as_(user)
        made = (await api.http.post("/v1/schedules", headers=h, json={**DAILY, "agent": agent["id"]})).json()
        await api.http.delete(f"/v1/agents/{agent['id']}", headers=api.admin)
        await make_due(api, made["id"])
        assert await api.c.schedules.start_due() == 0
        [entry] = (await api.http.get("/v1/schedules", headers=h)).json()["data"]
        assert entry["enabled"] is False and entry["last_error"]


async def test_an_agent_plans_and_cancels(make_settings: Any, user: str) -> None:
    async with running(make_settings(hitl={"policy": "none"}), worker=False) as api:
        agent, h = (
            await make_agent(api, tools=["create_schedule", "list_schedules", "cancel_schedule"]),
            api.as_(user),
        )
        at = (now() + timedelta(hours=1)).isoformat()
        run = await api.ask(
            h, "use create_schedule " + json.dumps({"task": "say hello", "at": at}), agent["slug"]
        )
        [made] = (await api.http.get("/v1/schedules", headers=h)).json()["data"]
        assert made["input"] == "say hello" and made["id"] in run["output"]
        assert made["id"] in (await api.ask(h, "use list_schedules", agent["slug"]))["output"]
        await make_due(api, made["id"])
        assert await api.c.schedules.start_due() == 1
        await api.ask(
            h, "use create_schedule " + json.dumps({"task": "daily", "cron": "0 9 * * *"}), agent["slug"]
        )
        assert await api.c.schedules.start_due() == 0  # a single time does not come again
        daily = next(
            s
            for s in (await api.http.get("/v1/schedules", headers=h)).json()["data"]
            if s["input"] == "daily"
        )
        stranger = await api.ask(
            api.as_("other-" + user),
            "use cancel_schedule " + json.dumps({"schedule_id": daily["id"]}),
            agent["slug"],
        )
        assert "not found" in stranger["output"]
        await api.ask(h, "use cancel_schedule " + json.dumps({"schedule_id": daily["id"]}), agent["slug"])
        assert "daily" not in str((await api.http.get("/v1/schedules", headers=h)).json()["data"])
