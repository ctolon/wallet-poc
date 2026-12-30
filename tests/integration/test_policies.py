"""Approval policies and the client's headers, from the request to the tool."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import EMAIL, Client, running

MESSAGE = f'Send {EMAIL} the message "hello"'


async def ask(api: Client, user: str, text: str, agent: str = "assistant", **headers: str) -> dict[str, Any]:
    r = await api.http.post(
        f"/v1/agents/{agent}/invoke", headers={**api.as_(user), **headers}, json={"input": text}
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    ("hitl", "greets", "sends"),
    [
        ({"policy": "all"}, "interrupted", "interrupted"),
        ({"policy": "none"}, "succeeded", "succeeded"),
        ({"policy": "all", "tools": {"send_*": {"required": False}}}, "interrupted", "succeeded"),
    ],
)
async def test_policies(make_settings: Any, user: str, hitl: dict[str, Any], greets: str, sends: str) -> None:
    async with running(make_settings(hitl=hitl), worker=False) as api:
        assert (await ask(api, user, "hello world"))["status"] == greets
        assert (await ask(api, user, MESSAGE))["status"] == sends


async def test_an_agent_can_ask_for_more(make_settings: Any, user: str) -> None:
    agent = {"system_prompt": "x", "tools": ["hello_world", "send_message"]}
    async with running(make_settings(hitl={"agents_may_skip": True}), worker=False) as api:
        for slug, approvals in (("strict", {"hello_*": "ask"}), ("loose", {"send_message": "skip"})):
            body = {"slug": slug, "name": slug, "config": {**agent, "approvals": approvals}}
            assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 201
        assert (await ask(api, user, "hello world", "strict"))["status"] == "interrupted"
        assert (await ask(api, user, MESSAGE, "loose"))["status"] == "succeeded"  # the ledger agrees


async def test_skipping_needs_permission(api: Client) -> None:
    config = {"system_prompt": "x", "tools": ["send_message"], "approvals": {"*": "skip"}}
    r = await api.http.post(
        "/v1/agents", headers=api.admin, json={"slug": "loose2", "name": "x", "config": config}
    )
    assert r.status_code == 422 and "agents_may_skip" in r.text


async def test_headers_reach_the_run_and_are_forgotten(make_settings: Any, user: str) -> None:
    async with running(make_settings(agents={"forward_headers": ["x-corp-*"]}), worker=False) as api:
        c = api.c
        run = await ask(api, user, MESSAGE, **{"X-Corp-Id": "7", "X-Other": "no"})
        assert run["status"] == "interrupted" and "client_headers" not in run
        async with c.uow() as uow:
            assert (await uow.runs.get(run["id"])).client_headers == {"x-corp-id": "7"}
        decisions = [{"approval_id": a["id"], "type": "reject"} for a in run["approvals"]]
        r = await api.http.post(
            f"/v1/runs/{run['id']}/resume",
            headers=api.as_(user),
            json={"decisions": decisions, "mode": "wait"},
        )
        assert r.json()["status"] == "succeeded", r.text
        async with c.uow() as uow:
            assert (await uow.runs.get(run["id"])).client_headers is None
        r = await api.http.post(
            "/v1/agents/assistant/invoke",
            headers={**api.as_(user), "X-Corp-Big": "x" * 20000},
            json={"input": "hi"},
        )
        assert r.status_code == 400


RELAXED = {"policy": "none", "untrusted": ["hello_world"]}


async def test_after_text_of_strangers_every_change_asks(make_settings: Any, user: str) -> None:
    async with running(make_settings(hitl=RELAXED), worker=False) as api:
        assert (await ask(api, user, MESSAGE))["status"] == "succeeded"
        first = await ask(api, user, "hello world")  # stands for a tool that reads the web
        assert first["status"] == "succeeded"

        async def then(text: str) -> dict[str, Any]:
            return await api.ask(api.as_(user), text, thread_id=first["thread_id"])

        run = await then(MESSAGE)
        assert run["status"] == "interrupted" and [a["tool"] for a in run["approvals"]] == ["send_message"]
        decisions = [{"approval_id": a["id"], "type": "approve"} for a in run["approvals"]]
        r = await api.http.post(
            f"/v1/runs/{run['id']}/resume",
            headers=api.as_(user),
            json={"decisions": decisions, "mode": "wait"},
        )
        assert r.json()["status"] == "succeeded"
        assert (await then("remember that I like tea"))[
            "status"
        ] == "interrupted"  # a note reaches later conversations


async def test_strangers_met_by_a_subagent_count_for_everybody(make_settings: Any, user: str) -> None:
    async with running(make_settings(hitl=RELAXED), worker=False) as api:
        sub = {"name": "writer", "description": "d", "system_prompt": "s", "tools": ["hello_world"]}
        body = {
            "slug": "boss",
            "name": "b",
            "config": {"system_prompt": "x", "tools": ["send_message"], "subagents": [sub]},
        }
        assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 201
        given = '{"agent_name": "writer", "task": "hello world"}'
        run = await ask(api, user, f"use task {given}", "boss")
        assert run["status"] == "succeeded", run
        r = await api.ask(api.as_(user), MESSAGE, "boss", thread_id=run["thread_id"])
        assert r["status"] == "interrupted"


async def test_nobody_can_approve_in_a_one_off_conversation(make_settings: Any, user: str) -> None:
    from wallet_assistant.adapters.llm.fake import ScriptedChatModel

    async with running(make_settings(hitl=RELAXED), worker=False) as api:
        ScriptedChatModel.seen.clear()
        ScriptedChatModel.offered.clear()
        body = {"model": "assistant", "messages": [{"role": "user", "content": f"hello from {user}"}]}
        assert (
            await api.http.post("/v1/chat/completions", headers=api.as_(user), json=body)
        ).status_code == 200
        requests = zip(ScriptedChatModel.seen, ScriptedChatModel.offered, strict=True)
        offered = {t for messages, names in requests if user in str(messages) for t in names}
        assert "hello_world" in offered and "send_message" not in offered
