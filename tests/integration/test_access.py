"""Who may use which agent and which knowledge base."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from tests.conftest import Client
from tests.integration.test_api import make_agent
from wallet_assistant.adapters.auth.claims import principal_of
from wallet_assistant.config.settings import ClaimSettings
from wallet_assistant.domain.models import Principal, allowed, new_id, now


@pytest.fixture
async def gateway(api: Client) -> dict[str, str]:
    """A key that acts for users and may speak for every group."""
    body = {"name": "gateway", "scopes": ["chat", "act_as", "agents:read"], "groups": ["*"]}
    key = (await api.http.post("/v1/admin/api-keys", headers=api.admin, json=body)).json()
    assert key["groups"] == ["*"]
    return {"X-API-Key": key["key"], "X-User-Id": f"u-{new_id()[:8]}"}


def of(key: dict[str, str], *groups: str) -> dict[str, str]:
    return {**key, "X-User-Groups": ", ".join(groups)}


async def test_an_agent_for_a_group_does_not_exist_for_others(api: Client, gateway: dict[str, str]) -> None:
    http, group = api.http, f"hr-{new_id()[:8]}"
    slug, id_ = (a := await make_agent(api, allowed_groups=[group]))["slug"], a["id"]
    inside, outside = of(gateway, group, "all"), of(gateway, "sales")
    body = {"input": "hi"}
    for path, json in (
        (f"/v1/agents/{slug}/invoke", body), (f"/v1/agents/{id_}/stream", body), (f"/v1/agents/{slug}/runs", body), ("/v1/threads", {"agent_id": slug}),
    ):  # fmt: skip
        assert (await http.post(path, headers=outside, json=json)).status_code == 404, path
        assert (await http.post(path, headers=inside, json=json)).status_code < 300, path
    assert (await http.get(f"/v1/agents/{slug}", headers=outside)).status_code == 404
    assert (await http.get(f"/v1/agents/{slug}/versions", headers=outside)).status_code == 404
    listed = {}
    for name, who in (("in", inside), ("out", outside)):
        slugs, cursor = set[str](), ""
        while True:
            page = (await http.get(f"/v1/agents?limit=2{cursor}", headers=who)).json()
            slugs |= {x["slug"] for x in page["data"]}
            if not page["next_cursor"]:
                break
            cursor = f"&cursor={page['next_cursor']}"
        listed[name] = slugs
    assert listed["in"] - listed["out"] == {slug}
    assert (
        await http.post(f"/v1/agents/{slug}/invoke", headers=api.admin | {"X-User-Id": "x"}, json=body)
    ).status_code == 200


async def test_the_other_protocols_ask_as_well(api: Client, gateway: dict[str, str]) -> None:
    group = f"hr-{new_id()[:8]}"
    slug = (await make_agent(api, allowed_groups=[group]))["slug"]
    inside, outside = of(gateway, group), of(gateway)
    chat = {"model": slug, "messages": [{"role": "user", "content": "hi"}]}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for who, status in ((outside, 404), (inside, 200)):
        reply = await api.http.post("/v1/chat/completions", headers=who, json=chat)
        if models_on := (await api.http.get("/v1/models", headers=who)).status_code == 200:
            assert reply.status_code == status, reply.text
        if models_on:
            models = await api.http.get("/v1/models", headers=who)
            assert (slug in {m["id"] for m in models.json()["data"]}) == (status == 200)
        tools = await api.http.post("/mcp", headers=who, json=call)
        if tools.status_code == 200:
            assert (slug.replace("-", "_") in tools.text) == (status == 200)
        card = await api.http.get(f"/a2a/{slug}/.well-known/agent-card.json", headers=who)
        assert card.status_code in (status, 404)


async def test_a_conversation_ends_when_the_right_is_withdrawn(api: Client, gateway: dict[str, str]) -> None:
    agent, mine = await make_agent(api), of(gateway, "sales")
    run = (
        await api.http.post(f"/v1/agents/{agent['slug']}/invoke", headers=mine, json={"input": "hi"})
    ).json()
    changed = await api.http.patch(
        f"/v1/agents/{agent['id']}", headers=api.admin, json={"allowed_groups": ["hr"]}
    )
    assert changed.json()["allowed_groups"] == ["hr"]
    more = {"input": "more", "thread_id": run["thread_id"]}
    assert (
        await api.http.post(f"/v1/agents/{agent['slug']}/invoke", headers=mine, json=more)
    ).status_code == 404
    assert (
        await api.http.get(f"/v1/threads/{run['thread_id']}/messages", headers=mine)
    ).status_code == 200  # still theirs to read
    back = await api.http.post(f"/v1/agents/{agent['id']}/rollback", headers=api.admin, json={"version": 1})
    assert back.json()["allowed_groups"] == ["hr"]  # an old version does not open it again
    for bad in (["a,b"], ["*"], [""]):
        assert (
            await api.http.patch(f"/v1/agents/{agent['id']}", headers=api.admin, json={"allowed_groups": bad})
        ).status_code == 422


async def test_a_key_hands_on_only_groups_of_its_own(api: Client) -> None:
    body = {"name": "k", "scopes": ["chat", "act_as"], "groups": ["sales"]}
    created = (await api.http.post("/v1/admin/api-keys", headers=api.admin, json=body)).json()
    key, slug = (
        {"X-API-Key": created["key"], "X-User-Id": "u"},
        (await make_agent(api, allowed_groups=["sales"]))["slug"],
    )

    async def status(headers: dict[str, str]) -> int:
        return (
            await api.http.post(f"/v1/agents/{slug}/invoke", headers=headers, json={"input": "hi"})
        ).status_code

    assert await status(of(key, "sales")) == 200
    for nobody in (key, of(key)):  # in no group, also when the gateway forgot to say so
        assert await status(nobody) == 404
    assert await status(of(key, "sales", "hr")) == 403
    rotated = await api.http.post(f"/v1/admin/api-keys/{created['id']}/rotate", headers=api.admin, json={})
    assert rotated.json()["groups"] == ["sales"]


async def test_a_knowledge_base_answers_only_its_groups(api: Client, gateway: dict[str, str]) -> None:
    http, h = api.http, api.admin
    ids = []
    for name, text, groups in (
        ("Open", "The office opens at nine.", []),
        ("Pay", "The salary band is 4711.", ["hr"]),
    ):
        kb = (
            await http.post("/v1/knowledge-bases", headers=h, json={"name": name, "allowed_groups": groups})
        ).json()
        file = (
            await http.post("/v1/files", headers=h, files={"file": (f"{name}.txt", text.encode())})
        ).json()
        doc = (
            await http.post(
                f"/v1/knowledge-bases/{kb['id']}/documents", headers=h, json={"file_id": file["id"]}
            )
        ).json()
        await ready(api, kb["id"], doc["id"])
        ids.append(kb["id"])
    slug = (await make_agent(api, tools=["search_knowledge"], knowledge_base_ids=ids))["slug"]

    async def answer(question: str, *groups: str) -> str:
        reply = await http.post(
            f"/v1/agents/{slug}/invoke", headers=of(gateway, *groups), json={"input": question}
        )
        return str(reply.json())

    pick = 'use search_knowledge {"query": "salary band", "knowledge_base": "Pay"}'
    assert "4711" in await answer(pick, "hr")
    refused = await answer(pick, "sales")
    assert "4711" not in refused and "Pay.txt" not in refused
    assert "nine" in await answer('use search_knowledge {"query": "office opens"}', "sales")
    closed = await http.patch(f"/v1/knowledge-bases/{ids[0]}", headers=h, json={"allowed_groups": ["hr"]})
    assert closed.json()["allowed_groups"] == ["hr"]
    assert "nine" not in await answer('use search_knowledge {"query": "office opens"}', "sales")


async def test_the_model_hears_only_of_knowledge_bases_the_user_may_read(api: Client) -> None:
    from wallet_assistant.agent_runtime.context import Wanted
    from wallet_assistant.application.ports import RunContext

    ids, http = list[str](), api.http
    for name, groups in (("Open", []), ("Closed", ["hr"])):
        body = {"name": name, "description": f"about {name}", "allowed_groups": groups}
        ids.append((await http.post("/v1/knowledge-bases", headers=api.admin, json=body)).json()["id"])
    found = await api.c.knowledge.readable(ids, ["sales"])
    assert [kb.name for kb in found] == ["Open"]
    assert {kb.name for kb in await api.c.knowledge.readable(ids, ["hr"])} == {"Open", "Closed"}
    source = api.c.runtime._harness.context.sources["knowledge_bases"]
    run = RunContext("r", "t", "u", "a", knowledge_base_ids=tuple(ids), groups=("sales",))
    assert await source.build(Wanted(run, "?")) == '[{"name": "Open", "about": "about Open"}]'


async def ready(api: Client, kb: str, doc: str) -> None:
    import asyncio

    async with asyncio.timeout(10):
        while (await api.http.get(f"/v1/knowledge-bases/{kb}/documents/{doc}", headers=api.admin)).json()[
            "status"
        ] != "ready":
            await asyncio.sleep(0.05)


async def started(api: Client, who: Principal, done: Any) -> Any:
    """The worker of the test application may have taken the schedule a moment before."""
    import asyncio

    async with asyncio.timeout(10):
        while True:
            await api.c.schedules.start_due()
            (one,) = await api.c.schedules.list(who, 10)
            if done(one):
                return one
            await asyncio.sleep(0.05)


async def test_schedules_keep_the_groups_of_their_user(api: Client, gateway: dict[str, str]) -> None:
    agent = await make_agent(api, allowed_groups=["hr"])
    me = Principal("t", "api_key", frozenset({"chat"}), f"u-{new_id()[:8]}", groups=frozenset({"hr"}))
    entry = await api.c.schedules.create(me, agent["slug"], "0 9 * * *", "UTC", "hi")
    async with api.c.uow() as uow:
        await uow.schedules.cas(entry.id, {}, next_run_at=now() - timedelta(minutes=1))
        await uow.commit()
    after = await started(api, me, lambda s: s.last_run_id)
    assert after.last_error is None
    await api.http.patch(f"/v1/agents/{agent['id']}", headers=api.admin, json={"allowed_groups": ["board"]})
    async with api.c.uow() as uow:
        await uow.schedules.cas(entry.id, {}, next_run_at=now() - timedelta(minutes=1))
        await uow.commit()
    after = await started(api, me, lambda s: s.last_error)
    assert not after.enabled and after.last_error == "agent not found"


def test_groups_come_from_the_claims() -> None:
    def groups(claims: dict[str, Any], **kw: Any) -> list[str]:
        return principal_of({"sub": "u", **claims}, ClaimSettings(**kw), "jwt").member_of

    assert groups({"groups": ["hr", "*"]}) == ["hr"]  # nobody becomes a member of everything by a name
    assert groups({"realm_access": {"roles": ["a"]}}, groups_claim="realm_access.roles") == ["a"]
    assert groups({"https://x.example/groups": "one"}, groups_claim="https://x.example/groups") == ["one"]
    assert groups({}) == [] and groups({"scope": "admin", "groups": ["hr"]}) == ["*"]
    assert (
        allowed([], []) and not allowed([], ["hr"]) and allowed(["*"], ["hr"]) and not allowed(["x"], ["hr"])
    )
