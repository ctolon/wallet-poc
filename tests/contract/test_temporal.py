"""The whole application with a real Temporal, one step at a time."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from tests.conftest import Client, running, sse
from tests.contract.containers import http_service
from tests.integration.test_runs import resume, start_send
from wallet_assistant.domain.models import new_id

pytestmark = pytest.mark.contract


@pytest.fixture(scope="module")
def address() -> Iterator[str]:
    command = "server start-dev --ip 0.0.0.0"
    with http_service("temporalio/temporal:1.11.0", 7233, "/", extra_ports=(8233,), command=command) as url:
        yield url.replace("http://", "")


@pytest.fixture(scope="module")
async def api(address: str, make_settings: Any) -> Any:
    queue = {"backend": "temporal", "url": address, "topic": f"t-{new_id()}", "temporal_mode": "steps"}
    async with running(make_settings(queue=queue)) as client:
        yield client


async def steps(api: Client, run_id: str) -> list[list[str]]:
    """The summaries of the activities of every workflow of a run, oldest first."""
    client = api.c.queue._of["runs"]._client
    found = []
    async for w in client.list_workflows(f"TaskQueue = '{api.c.settings.queue.topic}-runs'"):
        history = await client.get_workflow_handle(w.id).fetch_history()
        done = [
            client.data_converter.payload_converter.from_payload(e.user_metadata.summary)
            for e in history.events
            if e.HasField("activity_task_scheduled_event_attributes")
        ]
        if done and done[0] == f"run.execute {run_id}":
            assert "Bob" not in str(history.events)  # nothing of the conversation
            found.append((w.start_time, done))
    return [done for _, done in sorted(found, key=lambda x: x[0])]


async def shown(api: Client, run_id: str, workflows: int) -> list[list[str]]:
    for _ in range(50):  # the list of Temporal follows with a delay
        if len(found := await steps(api, run_id)) >= workflows:
            return found
        await asyncio.sleep(0.2)
    raise AssertionError(found)


async def test_a_request_is_done_step_by_step(api: Client, user: str) -> None:
    run = await api.ask(api.as_(user), "Bob says hello")
    assert run["status"] == "succeeded" and run["output"]
    assert (await shown(api, run["id"], 1))[0]


async def test_an_approval_is_a_second_workflow(api: Client, user: str) -> None:
    run = await start_send(api, user)
    done = (await resume(api, user, run)).json()
    assert done["status"] == "succeeded", done
    first, second = await shown(api, run["id"], 2)
    assert first[1:] == ["tools: send_message"] and second[1:]
    kinds = [
        k for k, *_ in sse((await api.http.get(f"/v1/runs/{run['id']}/events", headers=api.as_(user))).text)
    ]
    assert kinds.count("run.started") == 2 and kinds.count("run.succeeded") == 1  # not once for every step
