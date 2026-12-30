"""A2A with the official SDK as the client, and other agents as tools."""

from __future__ import annotations

import socket
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import httpx
import pytest
import uvicorn
from a2a.client import ClientConfig, create_client
from a2a.types import (
    CancelTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    Task,
    TaskState,
)
from a2a.utils.errors import A2AError

from tests.conftest import Client, running
from tests.integration.test_runs import SEND, sent

CARD = "http://test/a2a/assistant"


@pytest.fixture(scope="module")
async def api(make_settings: Any) -> Any:
    async with running(make_settings(a2a={"public_url": "http://test"})) as client:
        yield client


@asynccontextmanager
async def client(api: Client, user: str, streaming: bool = False) -> Any:
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, headers=api.as_(user), timeout=30) as http:
        yield await create_client(CARD, ClientConfig(httpx_client=http, streaming=streaming))


async def send(c: Any, text: str, **ids: str) -> Task:
    message = Message(message_id=str(uuid4()), role=Role.ROLE_USER, parts=[Part(text=text)], **ids)
    replies = [r async for r in c.send_message(SendMessageRequest(message=message))]
    return replies[-1].task


async def test_a_message_becomes_a_finished_task(api: Client, user: str) -> None:
    async with client(api, user) as c:
        task = await send(c, "hello")
        assert task.status.state == TaskState.TASK_STATE_COMPLETED
        assert task.artifacts[0].parts[0].text == "Echo: hello"
        again = await send(c, "second", context_id=task.context_id)
        assert again.context_id == task.context_id and again.id != task.id
        assert (await c.get_task(GetTaskRequest(id=task.id))).id == task.id
        assert len((await c.list_tasks(ListTasksRequest(context_id=task.context_id))).tasks) == 2
    run = (await api.http.get(f"/v1/runs/{task.id}", headers=api.as_(user))).json()
    assert run["output"] == "Echo: hello"  # the same run, seen through the ordinary API


async def test_streaming_sends_the_answer_in_pieces(api: Client, user: str) -> None:
    async with client(api, user, streaming=True) as c:
        said = "hello streaming world, again" * 6
        message = Message(message_id="m", role=Role.ROLE_USER, parts=[Part(text=said)])
        events = [e async for e in c.send_message(SendMessageRequest(message=message))]
    pieces = [e.artifact_update for e in events if e.HasField("artifact_update")]
    assert len(pieces) > 3 and pieces[-1].last_chunk
    expected = f"Echo: {said}"
    assert "".join(p.artifact.parts[0].text for p in pieces[:-1]) == expected
    assert pieces[-1].artifact.parts[0].text == expected
    assert events[-1].status_update.status.state == TaskState.TASK_STATE_COMPLETED


async def test_a_question_is_answered_with_text(api: Client, user: str) -> None:
    async with client(api, user) as c:
        task = await send(c, "ask me something")
        assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
        assert "Which colour? Options: red, blue" in task.status.message.parts[0].text
        done = await send(c, "green", task_id=task.id, context_id=task.context_id)
        assert done.artifacts[0].parts[0].text == "green"


async def test_approval_needs_an_exact_answer(api: Client, user: str) -> None:
    async with client(api, user) as c:
        task = await send(c, SEND)
        assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
        assert "ada@example.com" in task.status.message.parts[0].text
        with pytest.raises(A2AError):
            await send(c, "sure, if you say so", task_id=task.id, context_id=task.context_id)
        assert sent(api, user) == 0
        done = await send(c, "approve", task_id=task.id, context_id=task.context_id)
        assert done.id == task.id and done.status.state == TaskState.TASK_STATE_COMPLETED
        assert sent(api, user) == 1
        with pytest.raises(A2AError):
            await send(c, "approve", task_id=task.id, context_id=task.context_id)
    assert sent(api, user) == 1


async def test_tasks_are_private_and_can_be_cancelled(api: Client, user: str) -> None:
    async with client(api, user) as c, client(api, "someone-else") as other:
        task = await send(c, SEND)
        with pytest.raises(A2AError):
            await other.get_task(GetTaskRequest(id=task.id))
        with pytest.raises(A2AError):
            await other.cancel_task(CancelTaskRequest(id=task.id))
        with pytest.raises(A2AError):
            await send(other, "approve", task_id=task.id)
        with pytest.raises(A2AError):
            await send(other, "hello", context_id=task.context_id)
        waiting = await c.list_tasks(ListTasksRequest(status=TaskState.TASK_STATE_INPUT_REQUIRED))
        assert [t.id for t in waiting.tasks] == [task.id]
        assert not (await c.list_tasks(ListTasksRequest(status=TaskState.TASK_STATE_COMPLETED))).tasks
        with pytest.raises(A2AError):
            await c.list_tasks(ListTasksRequest(page_token="x"))
        cancelled = await c.cancel_task(CancelTaskRequest(id=task.id))
        assert cancelled.status.state == TaskState.TASK_STATE_CANCELED


async def test_credentials_are_required(api: Client) -> None:
    assert (await api.http.get("/a2a/assistant/.well-known/agent-card.json")).status_code == 401
    assert (await api.http.post("/a2a/assistant", json={})).status_code == 401


async def test_another_agent_is_a_tool_that_asks_first(make_settings: Any, user: str) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    async with running(make_settings(a2a={"public_url": f"http://127.0.0.1:{port}"})) as remote:
        server = uvicorn.Server(uvicorn.Config(remote.app, port=port, lifespan="off", log_level="warning"))
        import asyncio

        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.02)
        peer = {
            "url": f"http://127.0.0.1:{port}/a2a/assistant",
            "description": "Asks the other assistant.",
            "headers": remote.as_("partner"),
        }
        async with running(make_settings(a2a={"peers": {"partner": peer}}), worker=False) as api:
            body = {
                "slug": f"p-{user}",
                "name": "p",
                "config": {"system_prompt": "x", "tools": ["ask_partner"]},
            }
            assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 201
            run = await api.ask(api.as_(user), "ask peer how are you", body["slug"])
            assert run["status"] == "interrupted" and run["approvals"][0]["tool"] == "ask_partner"
            decisions = [{"approval_id": run["approvals"][0]["id"], "type": "approve"}]
            r = await api.http.post(
                f"/v1/runs/{run['id']}/resume",
                headers=api.as_(user),
                json={"decisions": decisions, "mode": "wait"},
            )
            assert "Echo: how are you" in r.json()["output"]
        server.should_exit = True
        await task
