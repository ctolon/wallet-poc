"""Workers with one role each, what repeats, and what a process says about itself."""

from __future__ import annotations

import asyncio
import datetime as dt
from contextlib import asynccontextmanager
from typing import Any

import pytest

from tests.conftest import not_in_workflows, running
from wallet_assistant.summary import dry_run
from wallet_assistant.worker.main import Worker
from wallet_assistant.worker.periodic import Periodic, _trigger, scheduler


@asynccontextmanager
async def workers(api: Any, *roles: list[str]) -> Any:
    stop = asyncio.Event()
    tasks = [asyncio.create_task(Worker(api.c, own).run(stop)) for own in roles]
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks)


@not_in_workflows
async def test_every_role_can_have_a_process_of_its_own(make_settings: Any, user: str) -> None:
    async with running(make_settings(), worker=False) as api:
        body = {"input": "hello"}
        run = (await api.http.post("/v1/agents/assistant/runs", headers=api.as_(user), json=body)).json()
        async with workers(api, ["webhooks"], ["scheduler"]):
            await asyncio.sleep(0.6)
            now = await api.until(api.as_(user), run["id"], "queued", "running", "succeeded")
            assert now["status"] == "queued"  # handed to the queue, but nobody does runs
            async with workers(api, ["runs"]):
                await api.until(api.as_(user), run["id"], "succeeded")


async def test_what_repeats() -> None:
    ran: list[str] = []

    async def fast() -> None:
        ran.append("fast")

    async def broken() -> None:
        ran.append("broken")
        raise RuntimeError("once more")

    jobs = [Periodic("fast", fast, 60), Periodic("broken", broken, 0.05), Periodic("nightly", fast, 60)]
    repeating = scheduler(jobs, {"fast": 0.05, "nightly": "0 3 * * *"})
    repeating.start()
    await asyncio.sleep(0.5)
    at = repeating.get_job("nightly").next_run_time
    repeating.shutdown(wait=False)
    assert ran.count("fast") > 2 and ran.count("broken") > 2
    assert (at.hour, at.minute) == (3, 0)
    with pytest.raises(ValueError, match="unknown jobs: nope; there are: fast, broken, nightly"):
        scheduler(jobs, {"nope": 5})


@pytest.mark.parametrize(
    ("cron", "weekday"), [("0 3 * * 0", 6), ("0 3 * * 7", 6), ("0 3 * * 1", 0), ("0 3 * * fri", 4)]
)
def test_weekdays_are_those_of_cron(cron: str, weekday: int) -> None:
    start = dt.datetime(2030, 1, 1, tzinfo=dt.UTC)
    assert _trigger(cron).get_next_fire_time(None, start).weekday() == weekday
    assert _trigger("*/2 1-5 * * 1-5").get_next_fire_time(None, start)


async def test_the_harness_describes_itself(api: Any, user: str) -> None:
    new = {"slug": "described", "name": "d", "config": {"system_prompt": "x"}}  # the newest ones are shown
    assert (await api.http.post("/v1/agents", headers=api.admin, json=new)).status_code in (201, 409)
    facts = (await api.http.get("/v1/admin/harness", headers=api.admin)).json()
    assert facts["tools"]["hello_world"] == "reads" and facts["tools"]["send_message"] == "asks first"
    assert (
        "StopLoops" in facts["agents"]["described"]["harness"]
        and facts["backends"]["queue"] == api.c.settings.queue.backend
    )
    assert (await api.http.get("/v1/admin/harness", headers=api.as_(user))).status_code == 403


async def test_the_description_can_be_switched_off(make_settings: Any) -> None:
    async with running(make_settings(features={"harness_info": False}), worker=False) as api:
        assert (await api.http.get("/v1/admin/harness", headers=api.admin)).status_code == 404


async def test_a_dry_run_reports_and_stops(make_settings: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert await dry_run(make_settings())
    said = capsys.readouterr().out
    assert "send_message asks first" in said and "database ok" in said and "file:" not in said
    assert not await dry_run(
        make_settings(database={"url": "postgresql://nobody:s3cret@127.0.0.1:1/x", "connect_timeout": 1})
    )
    said = capsys.readouterr().out
    assert "start" in said and "s3cret" not in said


async def test_the_banner_can_be_switched_off(make_settings: Any, capsys: pytest.CaptureFixture[str]) -> None:
    async with running(make_settings(telemetry={"banner": True}), worker=False):
        assert "hello_world reads" in capsys.readouterr().out
    async with running(make_settings(telemetry={"banner": False}), worker=False):
        assert "hello_world" not in capsys.readouterr().out
