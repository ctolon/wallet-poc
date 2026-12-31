"""Agents inside workflows of a real Temporal: what it sees, where the contents are, and a worker that dies.

`TEST_WORKFLOWS=<address of a Temporal> pytest tests/integration` runs all other tests in this mode too.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import pytest
import sqlalchemy as sa
from pydantic import BaseModel, SecretStr
from temporalio.service import RPCError

from tests.conftest import Client, running, steps_engine
from tests.contract.containers import http_service
from tests.integration.test_runs import SEND, resume, start_send
from wallet_assistant.adapters.persistence.tables import run_contents
from wallet_assistant.agent_runtime.outside import outside
from wallet_assistant.domain.models import new_id
from wallet_assistant.worker.main import Worker

pytestmark = pytest.mark.contract


@pytest.fixture(scope="module")
def address() -> Iterator[str]:
    if url := os.environ.get("TEST_TEMPORAL_URL"):
        yield url
        return
    command = "server start-dev --ip 0.0.0.0"
    with http_service("temporalio/temporal:1.11.0", 7233, "/", extra_ports=(8233,), command=command) as url:
        yield url.replace("http://", "")


@pytest.fixture
def workflows(address: str, redis_url: str, make_settings: Any) -> Any:
    def settings(**overrides: Any) -> Any:
        queue = {"backend": "temporal", "url": address, "topic": f"t-{new_id()}", "temporal_mode": "workflow"}
        return make_settings(
            queue=queue | overrides.pop("queue", {}),
            eventbus={"backend": "redis"},
            redis={"url": redis_url},
            **overrides,
        )

    return settings


@asynccontextmanager
async def working(settings: Any) -> AsyncIterator[Client]:
    async with running(settings, worker=False) as api:
        stop = asyncio.Event()
        worker = asyncio.create_task(Worker(api.c).run(stop))
        try:
            yield api
        finally:
            stop.set()
            await worker


def workflow(api: Client, run_id: str, round: int = 0) -> Any:
    return api.c.workflows._client.get_workflow_handle(
        f"{api.c.settings.queue.topic}-agents-{run_id}-{round}"
    )


async def activities(api: Client, run_id: str, round: int = 0) -> list[str]:
    history = await workflow(api, run_id, round).fetch_history()
    assert "ada@example.com" not in str(history) and "hi there" not in str(history)  # it is encrypted
    return [
        e.activity_task_scheduled_event_attributes.activity_type.name
        for e in history.events
        if e.activity_task_scheduled_event_attributes.activity_type.name
    ]


async def contents(api: Client, run_id: str) -> list[bytes | None]:
    async with steps_engine(api.c) as engine, engine.connect() as c:
        return [
            *(
                await c.execute(sa.select(run_contents.c.data).where(run_contents.c.run_id == run_id))
            ).scalars()
        ]


async def test_every_answer_is_an_activity_and_an_approval_another_workflow(
    workflows: Any, user: str
) -> None:
    async with working(workflows()) as api:
        run = await start_send(api, user)
        done = (await resume(api, user, run)).json()
        assert done["status"] == "succeeded", done
        assert await activities(api, run["id"]) and await activities(api, run["id"], 1)
        with pytest.raises(RPCError):
            await activities(api, run["id"], 2)


@pytest.mark.parametrize("place", ["database", "storage"])
async def test_large_contents_are_outside_and_go_with_the_conversation(
    workflows: Any, user: str, place: str
) -> None:
    async with working(workflows(queue={"contents": place, "contents_over_kb": 1})) as api:
        run = await api.ask(api.as_(user), "Echo this. " + "word " * 1000)
        assert run["status"] == "succeeded", run
        kept = await contents(api, run["id"])
        assert kept and all((x is None) == (place == "storage") for x in kept)
        assert not any(b"word word" in bytes(x) for x in kept if x)
        asked, delete = [], api.c.workflows._delete

        async def noted(workflow_id: str) -> None:
            await delete(workflow_id)
            asked.append(workflow_id)

        api.c.workflows._delete = noted
        r = await api.http.delete(f"/v1/threads/{run['thread_id']}", headers=api.as_(user))
        assert r.status_code == 204
        assert not await contents(api, run["id"])
        assert asked == [
            workflow(api, run["id"]).id
        ]  # Temporal removes what has just ended within a minute or two


DIES = """
import asyncio, json, os, sys
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.config import Settings
from wallet_assistant.worker.main import main

name = "_astream" if hasattr(ScriptedChatModel, "_astream") else "_stream"
real, asked = getattr(ScriptedChatModel, name), []

async def stops_at_the_second(*args, **kwargs):
    asked.append(1)
    if len(asked) > 1:  # the tool has done its work by now
        print("ASKED AGAIN", flush=True)
        await asyncio.sleep(600)
    async for part in real(*args, **kwargs):
        yield part

setattr(ScriptedChatModel, name, stops_at_the_second)
asyncio.run(main(Settings(_env_file=None, **json.loads(os.environ["SETTINGS"]))))
"""


def revealed(value: Any) -> Any:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, BaseModel):
        return {k: revealed(v) for k, v in value if k in value.model_fields_set}
    if isinstance(value, dict):
        return {k: revealed(v) for k, v in value.items()}
    return [revealed(v) for v in value] if isinstance(value, (list, tuple)) else value


@pytest.mark.parametrize("updated", [False, True])
async def test_a_worker_that_is_killed_repeats_nothing(workflows: Any, user: str, updated: bool) -> None:
    settings = workflows(queue={"lost_after_seconds": 15}, hitl={"policy": "none"})
    async with running(settings, worker=False) as api:
        dying = await asyncio.create_subprocess_exec(
            sys.executable, "-c", DIES, stdout=asyncio.subprocess.PIPE, env={**os.environ, "SETTINGS": json.dumps(revealed(settings), default=str)}
        )  # fmt: skip
        assert dying.stdout
        try:
            r = await api.http.post("/v1/agents/assistant/runs", headers=api.as_(user), json={"input": SEND})
            run = r.json()
            async with asyncio.timeout(40):
                while b"ASKED AGAIN" not in (line := await dying.stdout.readline()):
                    assert line, "the worker ended by itself"
        finally:
            dying.send_signal(signal.SIGKILL)
            await dying.wait()
        async with api.c.uow() as uow:
            before = await uow.tool_executions.find(run_id=run["id"])
        assert len(before) == 1
        if updated:  # the next version of the application does something else first
            think = api.c.runtime.think

            async def changed(run_id: str, report: Any) -> None:
                await outside("new", None, partial(asyncio.sleep, 0))
                await think(run_id, report)

            api.c.runtime.think = changed
        stop = asyncio.Event()
        other = asyncio.create_task(Worker(api.c).run(stop))
        try:
            done = await api.until(api.as_(user), run["id"], "succeeded", "failed", seconds=60)
        finally:
            stop.set()
            await other
        if updated:
            assert done["error"]["code"] == "unavailable", done
        else:
            assert done["status"] == "succeeded", done
        async with api.c.uow() as uow:
            assert [x.id for x in await uow.tool_executions.find(run_id=run["id"])] == [before[0].id]
        with pytest.raises(RPCError):  # the same workflow went on, and no other one was started
            await workflow(api, run["id"], 1).describe()
