"""Earlier conversations by meaning and by date, and what may become a note."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

from tests.conftest import Client
from tests.integration.test_api import make_agent
from wallet_assistant.application.recall import RecallService
from wallet_assistant.domain.models import Run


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
