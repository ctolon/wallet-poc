"""Conversations of one user that write to each other."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from tests.conftest import Client, running
from tests.integration.test_api import make_agent

TOOLS = ["hello_world", "list_conversations", "send_to_conversation"]


@pytest.fixture
async def talking(make_settings: Any) -> Any:
    async with running(
        make_settings(features={"conversation_messages": True}, agents={"max_message_hops": 2})
    ) as api:
        for slug, tools in (("talker", TOOLS), ("loner", ["hello_world"])):
            r = await api.http.post(
                "/v1/agents",
                headers=api.admin,
                json={"slug": slug, "name": slug, "config": {"system_prompt": "x", "tools": tools}},
            )
            assert r.status_code in (201, 409), r.text
        yield api


async def conversation(api: Client, h: dict[str, str], title: str, agent: str = "talker") -> str:
    r = await api.http.post("/v1/threads", headers=h, json={"agent_id": agent, "title": title})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def use(tool: str, **args: Any) -> str:
    return f"use {tool} {json.dumps(args)}"


async def runs_of(api: Client, h: dict[str, str], thread: str) -> list[dict[str, Any]]:
    return [r for r in (await api.http.get("/v1/runs", headers=h)).json()["data"] if r["thread_id"] == thread]


async def test_a_message_starts_a_run_in_the_other_conversation(talking: Client, user: str) -> None:
    api, h = talking, talking.as_(user)
    a, b = await conversation(api, h, "Research"), await conversation(api, h, "Report")
    await conversation(api, h, "Alone", "loner")
    listed = (await api.ask(h, use("list_conversations"), "talker", thread_id=a))["output"]
    assert b in listed and "Report" in listed and "Alone" not in listed and a not in listed
    sent = await api.ask(
        h, use("send_to_conversation", conversation_id=b, text="the numbers are in"), "talker", thread_id=a
    )
    assert "Delivered" in sent["output"], sent
    [run] = await runs_of(api, h, b)
    done = await api.until(h, run["id"], "succeeded")
    assert (
        "the numbers are in" in done["output"]
        and "not from the user" in done["output"]
        and "Research" in done["output"]
    )
    data = (await api.http.post("/v1/privacy/export", headers=h)).json()
    assert [m["text"] for m in data["conversation_messages"]] == ["the numbers are in"]


async def test_only_ones_own_conversations_that_take_part(talking: Client, user: str) -> None:
    api, h = talking, talking.as_(user)
    a = await conversation(api, h, "A")
    foreign, alone = (
        await conversation(api, api.as_("somebody-else"), "theirs"),
        await conversation(api, h, "B", "loner"),
    )
    for to in (foreign, alone, a, "nothing"):
        out = (
            await api.ask(h, use("send_to_conversation", conversation_id=to, text="x"), "talker", thread_id=a)
        )["output"]
        assert "no such conversation" in out, out
    once = await api.ask(h, use("send_to_conversation", conversation_id=a, text="x"), "talker")
    assert "Delivered" in once["output"] or "one-off" in once["output"]


async def test_a_busy_conversation_gets_it_afterwards(talking: Client, user: str) -> None:
    api, h = talking, talking.as_(user)
    a, b = await conversation(api, h, "A"), await conversation(api, h, "B")
    made = await api.http.post("/v1/agents/talker/runs", headers=h, json={"input": "hi", "thread_id": b})
    await api.until(h, made.json()["id"], "succeeded")
    async with api.c.uow() as uow:  # as if it still worked
        await uow.runs.cas(made.json()["id"], {}, status="interrupted")
        await uow.commit()
    for text in ("one", "two"):
        out = (
            await api.ask(h, use("send_to_conversation", conversation_id=b, text=text), "talker", thread_id=a)
        )["output"]
        assert "busy" in out, out
    assert await api.c.messages.deliver_all() == 0
    async with api.c.uow() as uow:
        await uow.runs.cas(made.json()["id"], {}, status="succeeded")
        await uow.commit()
    await api.c.messages.deliver_all()  # unless the worker was faster
    new = [r for r in await runs_of(api, h, b) if r["id"] != made.json()["id"]]
    assert len(new) == 1
    out = (await api.until(h, new[0]["id"], "succeeded"))["output"]
    assert out.index("one") < out.index("two")


async def test_messages_that_do_not_fit_together_come_one_after_the_other(
    make_settings: Any, user: str
) -> None:
    async with running(
        make_settings(features={"conversation_messages": True}, runs={"max_input_chars": 2000})
    ) as api:
        h, slug = api.as_(user), (await make_agent(api, tools=TOOLS))["slug"]
        a, b = await conversation(api, h, "A", slug), await conversation(api, h, "B", slug)
        for text in ("one " + "x" * 1200, "two " + "y" * 1200):
            out = (
                await api.ask(h, use("send_to_conversation", conversation_id=b, text=text), slug, thread_id=a)
            )["output"]
            assert "Delivered" in out or "busy" in out, out
        async with asyncio.timeout(20):
            while (
                len(
                    said := [
                        r["output"] or "" for r in await runs_of(api, h, b) if r["status"] == "succeeded"
                    ]
                )
                < 2
            ):
                await api.c.messages.deliver_all()
                await asyncio.sleep(0.05)
        assert sorted("one" if "one x" in x else "two" for x in said) == ["one", "two"]
        long = await api.ask(
            h, use("send_to_conversation", conversation_id=b, text="z" * 1600), slug, thread_id=a
        )
        assert "1 to 1500 characters" in long["output"]


async def test_they_do_not_write_to_each_other_for_ever(talking: Client, user: str) -> None:
    api, h = talking, talking.as_(user)
    a, b = await conversation(api, h, "A"), await conversation(api, h, "B")
    # The text is itself an order to the scripted model, so B writes back, and A once more.
    back = use("send_to_conversation", conversation_id=b, text="third")
    first = use("send_to_conversation", conversation_id=a, text=back)
    await api.ask(h, use("send_to_conversation", conversation_id=b, text=first), "talker", thread_id=a)

    async def outputs() -> list[str]:
        return [r["output"] or "" for t in (a, b) for r in await runs_of(api, h, t)]

    async with asyncio.timeout(20):
        while not any("often enough" in x for x in await outputs()):
            await asyncio.sleep(0.05)
    async with api.c.uow() as uow:
        assert sorted(m.hops for m in await uow.conversation_messages.find(user_id=user)) == [1, 2]


async def test_the_same_call_sends_once(talking: Client, user: str) -> None:
    from wallet_assistant.application.ports import RunContext

    api, h = talking, talking.as_(user)
    a, b = await conversation(api, h, "A"), await conversation(api, h, "B")
    run = await api.ask(h, "hi", "talker", thread_id=a)
    async with api.c.uow() as uow:
        stored = await uow.runs.get(run["id"])
    assert stored
    ctx = RunContext(
        **{
            **{f: getattr(stored, f) for f in ("user_id", "thread_id") if hasattr(stored, f)},
            "run_id": run["id"],
            "agent_id": stored.agent_id,
        }
    )
    for _ in range(2):
        await api.c.messages.send(ctx, "call-1", b, "once")
    async with api.c.uow() as uow:
        assert len(await uow.conversation_messages.find(user_id=user)) == 1
    # Not left for the application of the next module, which uses the same database.
    async with asyncio.timeout(20):
        while [r["status"] for r in await runs_of(api, h, b)] != ["succeeded"]:
            await api.c.messages.deliver_all()
            await asyncio.sleep(0.05)


async def test_a_deleted_conversation_takes_its_messages_along(talking: Client, user: str) -> None:
    api, h = talking, talking.as_(user)
    a, b = await conversation(api, h, "A"), await conversation(api, h, "B")
    await api.ask(h, use("send_to_conversation", conversation_id=b, text="x"), "talker", thread_id=a)
    [run] = await runs_of(api, h, b)
    await api.until(h, run["id"], "succeeded")
    assert (await api.http.delete(f"/v1/threads/{b}", headers=h)).status_code == 204
    async with api.c.uow() as uow:
        assert await uow.conversation_messages.find(user_id=user) == []


async def test_off_by_default(api: Client) -> None:
    assert not {"list_conversations", "send_to_conversation"} & {t["name"] for t in api.c.runtime.tools()}
