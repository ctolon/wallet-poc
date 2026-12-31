"""Folders of an agent that are kept elsewhere: results in the file storage, and documents that can only be read."""

from __future__ import annotations

from typing import Any

from tests.conftest import Client
from tests.integration.test_api import make_agent
from tests.integration.test_knowledge import indexed
from wallet_assistant.adapters.persistence import rotate


async def listed(api: Client, user: str, **params: str) -> list[dict[str, Any]]:
    r = await api.http.get("/v1/artifacts", headers=api.as_(user), params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def test_results_can_be_downloaded_and_go_with_the_conversation(api: Client, user: str) -> None:
    agent, h = await make_agent(api, files="scratch", artifacts=True), api.as_(user)
    run = await api.ask(h, "write file /artifacts/report.md", agent["slug"])
    [found] = await listed(api, user, thread_id=run["thread_id"])
    assert found["path"] == "/report.md" and found["size"] > 0
    file = await api.http.get(f"/v1/artifacts/{found['id']}/content", headers=h)
    assert file.status_code == 200 and "write file /artifacts/report.md" in file.text
    again = await api.ask(h, "read file /artifacts/report.md", agent["slug"], thread_id=run["thread_id"])
    assert "write file /artifacts/report.md" in again["output"]
    other = api.as_("other-" + user)
    assert (await api.http.get(f"/v1/artifacts/{found['id']}/content", headers=other)).status_code == 404
    assert await listed(api, "other-" + user) == []
    branch = await api.http.post(
        f"/v1/threads/{run['thread_id']}/branch", headers=h, json={"run_id": run["id"]}
    )
    assert branch.status_code == 201, branch.text
    assert (await api.http.delete(f"/v1/threads/{run['thread_id']}", headers=h)).status_code == 204
    [copy] = await listed(api, user)  # that of the branch
    assert copy["id"] != found["id"] and copy["thread_id"] == branch.json()["id"]
    assert (await api.http.get(f"/v1/artifacts/{copy['id']}/content", headers=h)).text == file.text
    assert (await api.http.delete(f"/v1/artifacts/{copy['id']}", headers=h)).status_code == 204
    assert await listed(api, user) == []


async def test_erasing_a_user_removes_the_results(api: Client, user: str) -> None:
    agent, h = await make_agent(api, files="scratch", artifacts=True), api.as_(user)
    await api.ask(h, "write file /artifacts/a.txt", agent["slug"])
    assert "a.txt" in (await api.http.post("/v1/privacy/export", headers=h)).text
    await api.http.post("/v1/privacy/erase", headers=h)
    assert await listed(api, user) == []


async def test_documents_can_be_read_as_files_but_not_changed(api: Client, user: str) -> None:
    kb = await indexed(api, "The transfer fee is 8 euros.")
    agent, h = (
        await make_agent(api, files="scratch", knowledge_files=True, knowledge_base_ids=[kb]),
        api.as_(user),
    )
    seen = await api.ask(h, "read file /knowledge/base/fees.txt", agent["slug"])
    assert "8 euros" in seen["output"], seen
    refused = await api.ask(h, "write file /knowledge/base/fees.txt", agent["slug"])
    assert refused["status"] == "succeeded" and any(
        x in refused["output"].lower() for x in ("only be read", "denied")
    ), refused
    assert "8 euros" in (await api.ask(h, "read file /knowledge/base/fees.txt", agent["slug"]))["output"]


async def test_a_new_key_covers_the_results(api: Client, user: str) -> None:
    agent = await make_agent(api, files="scratch", artifacts=True)
    await api.ask(api.as_(user), "write file /artifacts/r.md", agent["slug"])
    renewed: list[str] = []

    class Seen:
        async def renew(self, key: str) -> int:
            renewed.append(key)
            return 1

    await rotate._uploads(api.c.engine, Seen())
    async with api.c.uow() as uow:
        [found] = await uow.artifacts.find(user_id=user)
    assert found.storage_key in renewed
