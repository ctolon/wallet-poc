"""The AG-UI endpoint: event order, approval as an interrupt, isolation."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from ag_ui.core import EventType

from tests.conftest import EMAIL, running
from tests.integration.test_runs import SEND, sent


@pytest.fixture
async def ui(make_settings):
    async with running(make_settings(features={"agui": True})) as api:
        yield api


async def send(
    api: Any, who: str, thread: str, text: str = "", **extra: Any
) -> tuple[int, list[dict[str, Any]]]:
    messages = [{"id": "m", "role": "user", "content": text}] if text else []
    body = {
        "threadId": thread,
        "runId": "client-run",
        "state": {},
        "messages": messages,
        "tools": [],
        "context": [],
        "forwardedProps": {},
        **extra,
    }
    r = await api.http.post("/v1/agents/assistant/agui", headers=api.as_(who), json=body)
    assert "\r" not in r.text  # the official client does not understand CRLF
    return r.status_code, [json.loads(x[6:]) for x in r.text.splitlines() if x.startswith("data: ")]


async def test_answer_is_a_valid_event_sequence(ui, user):
    thread = str(uuid4())
    status, events = await send(ui, user, thread, "hello world")
    kinds = [e["type"] for e in events]
    assert status == 200 and set(kinds) <= {str(x.value) for x in EventType}
    assert kinds[0] == "RUN_STARTED" and kinds[-1] == "RUN_FINISHED"
    assert events[-1]["outcome"]["type"] == "success" and events[-1]["runId"] == "client-run"
    assert kinds.count("TEXT_MESSAGE_START") == kinds.count("TEXT_MESSAGE_END") > 0
    assert "TOOL_CALL_START" in kinds
    assert (await send(ui, user, thread, "hello"))[0] == 200  # the same conversation goes on


async def test_approval_is_an_interrupt(ui, user):
    thread, before = str(uuid4()), sent(ui, user)
    _, events = await send(ui, user, thread, SEND)
    [asked] = events[-1]["outcome"]["interrupts"]
    assert asked["metadata"]["args"]["to"] == EMAIL and asked["expiresAt"]

    def answer(payload: Any) -> dict[str, Any]:
        return {"resume": [{"interruptId": asked["id"], "status": "resolved", "payload": payload}]}

    for bad in ({"approved": "false"}, {"approved": 1}, {}, None, "yes"):
        assert (await send(ui, user, thread, **answer(bad)))[0] == 400
    assert (await send(ui, "someone-else", thread, **answer({"approved": True})))[0] == 409
    assert sent(ui, user) == before
    status, events = await send(ui, user, thread, **answer({"approved": True}))
    assert status == 200 and events[-1]["outcome"]["type"] == "success"
    assert sent(ui, user) - before == 1
    assert (await send(ui, user, thread, **answer({"approved": True})))[0] == 409  # one use


async def test_a_question_is_answered_with_text(ui, user):
    thread = str(uuid4())
    _, events = await send(ui, user, thread, "ask me something")
    [asked] = events[-1]["outcome"]["interrupts"]
    assert asked["reason"] == "input_required" and asked["message"] == "Which colour?"
    entry = {"interruptId": asked["id"], "status": "resolved"}
    assert (await send(ui, user, thread, resume=[{**entry, "payload": {"approved": True}}]))[0] == 422
    _, events = await send(ui, user, thread, resume=[{**entry, "payload": {"answer": "green"}}])
    assert "green" in "".join(e.get("delta", "") for e in events)


async def test_cancelled_interrupt_rejects(ui, user):
    thread, before = str(uuid4()), sent(ui, user)
    _, events = await send(ui, user, thread, SEND)
    entry = {"interruptId": events[-1]["outcome"]["interrupts"][0]["id"], "status": "cancelled"}
    status, events = await send(ui, user, thread, resume=[entry])
    assert status == 200 and events[-1]["type"] == "RUN_FINISHED"
    assert sent(ui, user) == before


async def test_foreign_thread_and_client_tools_are_refused(ui, user):
    thread = str(uuid4())
    await send(ui, user, thread, "hello")
    assert (await send(ui, "someone-else", thread, "hello"))[0] == 404
    assert (await send(ui, user, "../x", "hello"))[0] == 400
    tool = {"name": "x", "description": "", "parameters": {}}
    assert (await send(ui, user, thread, "hello", tools=[tool]))[0] == 400


async def test_decision_must_name_the_agent_of_the_thread(ui, user):
    config = {"system_prompt": "x", "tools": ["hello_world"]}
    slug = f"other-{uuid4().hex[:8]}"
    r = await ui.http.post("/v1/agents", headers=ui.admin, json={"slug": slug, "name": "o", "config": config})
    assert r.status_code == 201
    thread = str(uuid4())
    _, events = await send(ui, user, thread, SEND)
    entry = {
        "interruptId": events[-1]["outcome"]["interrupts"][0]["id"],
        "status": "resolved",
        "payload": {"approved": True},
    }
    body = {"threadId": thread, "runId": "r", "messages": [], "resume": [entry]}
    assert (await ui.http.post(f"/v1/agents/{slug}/agui", headers=ui.as_(user), json=body)).status_code == 409
