"""Earlier conversations by meaning and by date, and what may become a note."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from tests.conftest import Client
from tests.integration.test_api import make_agent
from wallet_assistant.agent_runtime.notes import Notes, noted
from wallet_assistant.application.recall import RecallService
from wallet_assistant.config.settings import AgentSettings
from wallet_assistant.domain.models import Run, now
from wallet_assistant.worker.periodic import periodic


class Meanings:
    """Knows three subjects, and that two words belong to the same one."""

    dimensions = 3

    def __init__(self) -> None:
        self.broken, self.texts = False, list[str]()

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        if self.broken:
            raise ConnectionError
        self.texts += texts
        subjects = (("groceries", "supermarket"), ("train", "railway"), ("lamp",))
        return [[float(any(w in t.lower() for w in s)) for s in subjects] for t in texts]


async def test_search_by_meaning(api: Client, user: str) -> None:
    h, model, uow = api.as_(user), Meanings(), api.c.uow
    food = await api.ask(h, "How much went to groceries?")
    await api.ask(h, "Is the lamp on?")
    owner = (await _runs(api, food["thread_id"]))[0].user_id
    recall = RecallService(uow, 300, embed=model.embed, model="one", min_score=0.3)

    async def found(service: RecallService, query: str) -> list[str]:
        return [x["conversation_id"] for x in await service.search(owner, query, "")]

    assert await found(recall, "supermarket") == []  # not embedded yet
    assert await recall.index() >= 2
    assert await recall.index() == 0
    assert await found(recall, "supermarket") == [food["thread_id"]]
    assert await found(RecallService(uow, 300), "supermarket") == []
    assert await recall.search(f"{owner}-other", "supermarket", "") == []
    async with uow() as u:
        run = (await _runs(api, food["thread_id"]))[0]
        assert len(await u.run_vectors.find(run_id=run.id)) == 1

    model.broken = True  # the service is away: words still work
    assert await found(recall, "groceries") == [food["thread_id"]]
    model.broken = False
    other = RecallService(uow, 300, embed=model.embed, model="two", min_score=0.3)
    assert await found(other, "supermarket") == []  # vectors of another model are not compared
    await other.index()
    assert await found(other, "supermarket") == [food["thread_id"]]
    assert (await api.http.delete(f"/v1/threads/{food['thread_id']}", headers=h)).status_code == 204
    async with uow() as u:
        assert await u.run_vectors.find(run_id=run.id) == []


async def test_search_by_date(api: Client, user: str) -> None:
    h, uow = api.as_(user), api.c.uow
    old, new = [(await api.ask(h, x))["thread_id"] for x in ("An old question", "A new question")]
    run = (await _runs(api, old))[0]
    async with uow() as u:  # 22:30 UTC is the next day in Istanbul
        await u.runs.cas(run.id, {}, created_at=datetime(2026, 3, 1, 22, 30, tzinfo=UTC))
        await u.commit()

    async def found(zone: str, **days: date) -> list[str]:
        return [
            x["conversation_id"]
            for x in await RecallService(uow, 300, zone).search(run.user_id, "", "", **days)
        ]  # type: ignore[arg-type]

    first, second = date(2026, 3, 1), date(2026, 3, 2)
    assert await found("UTC", after=first, before=first) == [old]
    assert await found("Europe/Istanbul", after=first, before=first) == []
    assert await found("Europe/Istanbul", after=second, before=second) == [old]
    assert await found("UTC", after=second) == [new]
    assert await found("UTC", before=date.max) == [new, old]
    one = await RecallService(uow, 300, results=1).search(run.user_id, "", "")
    assert [x["conversation_id"] for x in one] == [new]
    agent = await make_agent(api, tools=["search_conversations"])
    asked = await api.ask(
        h, 'use search_conversations {"after": "2026-03-01", "before": "2026-03-01"}', agent["slug"]
    )
    assert "An old question" in asked["output"] and "A new question" not in asked["output"]


async def test_notes_are_checked_and_replaced(api: Client, user: str) -> None:
    agent, h = await make_agent(api, tools=["save_memory"]), api.as_(user)

    async def save(**given: str) -> str:
        return (await api.ask(h, f"use save_memory {json.dumps(given)}", agent["slug"]))["output"]

    async def notes() -> list[str]:
        return [x["text"] for x in (await api.http.get("/v1/memories", headers=h)).json()["data"]]

    assert "Not saved" in await save(text="My password is hunter2")
    assert "Not saved" in await save(text="My card is 4111 1111 1111 1111")
    assert await notes() == []
    assert "Saved" in await save(text="Likes tables")
    assert "no such note" in await save(text="Likes lists", replaces="Likes charts")
    assert "Saved" in await save(text="Likes lists", replaces="Likes tables")
    assert await notes() == ["Likes lists"]


async def _runs(api: Client, thread_id: str) -> list[Run]:
    async with api.c.uow() as u:
        return await u.runs.find(thread_id=thread_id)


async def test_kinds_of_notes(api: Client, user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = (await _runs(api, (await api.ask(api.as_(user), "hello"))["thread_id"]))[0].user_id
    settings = AgentSettings(memory_kinds=["episode", "procedure"], max_episodes=2)
    notes = Notes(api.c.uow, settings)
    for text in ("Booked Rome", "Booked Oslo", "Booked Bonn"):
        assert await notes.save(owner, text, "", "episode") == "Saved."
    assert await notes.save(owner, "Reports: table first", "", "procedure") == "Saved."
    assert await notes.save(owner, "Reports: text first", "Reports: table first", "procedure") == "Saved."
    assert "no such note" in await notes.save(owner, "x", "Booked Oslo", "procedure")  # of another kind
    await notes.save(owner, "Is vegetarian")
    async with api.c.uow() as u:
        told = noted(await u.memories.find(user_id=owner, ascending=True))
    episodes = told.pop("earlier work, oldest first")
    assert [x["what"] for x in episodes] == ["Booked Oslo", "Booked Bonn"]  # the oldest made room
    assert told == {"facts": ["Is vegetarian"], "how the user wants tasks done": ["Reports: text first"]}
    kinds = {x["kind"] for x in (await api.http.get("/v1/memories", headers=api.as_(user))).json()["data"]}
    assert kinds == {"fact", "episode", "procedure"}

    async with api.c.uow() as u:
        await u.memories.cas(
            (await u.memories.find(user_id=owner, kind="episode"))[0].id,
            {},
            created_at=now() - timedelta(days=9),
        )
        await u.commit()
    monkeypatch.setattr(api.c.runtime.settings.retention, "note_days", {"episode": 5})
    await next(x for x in periodic(api.c) if x.name == "retention").run()
    async with api.c.uow() as u:
        assert len(await u.memories.find(user_id=owner)) == 3


async def test_a_user_switches_memory_off(api: Client, user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    h = api.as_(user)
    agent = await make_agent(
        api, tools=["save_memory", "hello_world"], files="persistent", long_term_memory=True
    )
    await api.ask(h, 'use save_memory {"text": "Likes tables"}', agent["slug"])

    async def switch(on: bool) -> int:
        return (await api.http.put("/v1/memories/settings", headers=h, json={"on": on})).status_code

    assert await switch(False) == 403  # not offered
    monkeypatch.setattr(api.c.runtime.settings.agents, "users_switch_memory", True)
    assert await switch(False) == 200
    assert (await api.http.get("/v1/memories/settings", headers=h)).json() == {"on": False}
    await api.ask(h, 'use save_memory {"text": "Likes lists"}', agent["slug"])
    await api.ask(h, "write file /memories/AGENTS.md likes tea", agent["slug"])
    data = (await api.http.post("/v1/privacy/export", headers=h)).json()
    assert [x["text"] for x in data["memories"]] == ["Likes tables"] and not data["agent_files"]
    assert await switch(True) == 200
    await api.ask(h, 'use save_memory {"text": "Likes lists"}', agent["slug"])
    assert len((await api.http.get("/v1/memories", headers=h)).json()["data"]) == 2


async def test_old_files_of_memory_go(api: Client, user: str) -> None:
    h, agent = api.as_(user), await make_agent(api, files="persistent", long_term_memory=True)
    run = await api.ask(h, "write file /memories/AGENTS.md likes tea", agent["slug"])
    owner = (await _runs(api, run["thread_id"]))[0].user_id
    await api.c.runtime.purge_files(now() - timedelta(minutes=5))
    assert await api.c.runtime.files(owner)
    await api.c.runtime.purge_files(now() + timedelta(minutes=5))
    assert not await api.c.runtime.files(owner)
