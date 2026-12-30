"""How passages are found: weights, filters, rights of documents, neighbours. On every database."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import Client
from tests.integration.test_api import make_agent
from wallet_assistant.application.knowledge import check_filter, scored
from wallet_assistant.application.ports import SearchHit
from wallet_assistant.domain.errors import ValidationFailed


async def indexed(api: Client, kb: str) -> None:
    async with asyncio.timeout(10):
        while {
            d["status"]
            for d in (await api.http.get(f"/v1/knowledge-bases/{kb}/documents", headers=api.admin)).json()[
                "data"
            ]
        } != {"ready"}:
            await asyncio.sleep(0.03)


async def base(api: Client, docs: dict[str, tuple[str, dict[str, Any]]], **config: Any) -> str:
    """A knowledge base with these documents: name -> (text, metadata and allowed_groups)."""
    r = await api.http.post("/v1/knowledge-bases", headers=api.admin, json={"name": "k", **config})
    assert r.status_code == 201, r.text
    kb = r.json()["id"]
    for name, (text, about) in docs.items():
        f = (
            await api.http.post(
                "/v1/files", headers=api.admin, files={"file": (name, text.encode(), "text/plain")}
            )
        ).json()["id"]
        r = await api.http.post(
            f"/v1/knowledge-bases/{kb}/documents", headers=api.admin, json={"file_id": f, **about}
        )
        assert r.status_code == 202, r.text
    if docs:
        await indexed(api, kb)
    return kb


async def find(api: Client, kb: str, query: str, **more: Any) -> list[str]:
    r = await api.http.post(
        f"/v1/knowledge-bases/{kb}/search", headers=api.admin, json={"query": query, **more}
    )
    assert r.status_code == 200, r.text
    return [h["source"].split(",")[0].split(" >")[0] for h in r.json()["data"]]


DOCS: dict[str, tuple[str, dict[str, Any]]] = {
    "a24.txt": (
        "the pen costs three euros",
        {"metadata": {"year": 2024, "team": "sales", "tags": ["price", "old"]}},
    ),
    "a25.txt": (
        "the pen costs four euros",
        {"metadata": {"year": 2025, "team": "sales", "tags": ["price"], "valid": "2025-06-30"}},
    ),
    "a26.txt": ("the pen costs five euros", {"metadata": {"year": 2026, "team": "it's", "open": True}}),
    "none.txt": ("the pen is blue", {}),
}


FILTERS: list[tuple[dict[str, Any], str]] = [
    ({"year": 2025}, "a25"),
    ({"year": [2024, 2026]}, "a24 a26"),
    ({"year": {"gte": 2025}}, "a25 a26"),
    ({"year": {"gt": 2024, "lt": 2026}}, "a25"),
    ({"team": "sales", "year": {"lte": 2024}}, "a24"),
    ({"team": "it's"}, "a26"),
    ({"team": {"not": "sales"}}, "a26 none"),
    ({"tags": "old"}, "a24"),
    ({"tags": {"not": ["old"]}}, "a25 a26 none"),
    ({"valid": {"gte": "2025-01-01"}}, "a25"),
    ({"team": {"gte": 5}}, ""),  # a number and a word are not compared
    ({"open": True}, "a26"),
    ({"filename": {"prefix": "a2"}, "year": {"not": 2025}}, "a24 a26"),
    ({"no_such": 1}, ""),
]


@pytest.mark.parametrize("mode", ["hybrid", "vector", "words"])
async def test_filters(api: Client, mode: str) -> None:
    kb = await base(api, DOCS)
    for given, names in FILTERS:
        found = await find(api, kb, "pen", filter=given, limit=10, options={"search": mode})
        assert sorted(x.removesuffix(".txt") for x in found) == names.split(), given


def test_filters_that_make_no_sense() -> None:
    for bad in (
        {"a b": 1},
        {"a": {}},
        {"a": {"like": "x"}},
        {"a": []},
        {"a": None},
        {"a": {"gte": [1]}},
        {"a": {"prefix": 1}},
        {"a": [{}]},
    ):
        with pytest.raises(ValidationFailed):
            check_filter(bad)


async def test_a_filter_with_many_documents(api: Client) -> None:
    kb = await base(api, DOCS)
    s = api.c.runtime.settings.knowledge
    s.max_filtered_documents = 1
    try:
        assert await find(api, kb, "pen", filter={"team": "sales"}, options={"search": "vector"}) in (
            ["a24.txt", "a25.txt"],
            ["a25.txt", "a24.txt"],
        )
    finally:
        s.max_filtered_documents = 2000


async def test_a_document_can_be_closed_to_others(api: Client, user: str) -> None:
    kb = await base(
        api,
        {
            "open.txt": ("the salary is public", {}),
            "secret.txt": ("the salary is a million", {"allowed_groups": ["hr"]}),
        },
    )
    assert sorted(await find(api, kb, "salary")) == [
        "open.txt",
        "secret.txt",
    ]  # who manages it sees everything
    assert (
        await find(api, kb, "salary", groups=[])
        == await find(api, kb, "salary", groups=["it"])
        == ["open.txt"]
    )
    assert sorted(await find(api, kb, "salary", groups=["hr"])) == ["open.txt", "secret.txt"]
    agent = await make_agent(api, tools=["search_knowledge"], knowledge_base_ids=[kb])
    r = await api.ask(api.as_(user), 'use search_knowledge {"query": "salary"}', agent["slug"])
    assert "public" in r["output"] and "million" not in str(r)
    # opened and closed without indexing again
    docs = (await api.http.get(f"/v1/knowledge-bases/{kb}/documents", headers=api.admin)).json()["data"]
    secret = next(d for d in docs if d["filename"] == "secret.txt")
    url = f"/v1/knowledge-bases/{kb}/documents/{secret['id']}"
    r = await api.http.patch(url, headers=api.admin, json={"allowed_groups": [], "metadata": {"kind": "pay"}})
    assert r.json()["metadata"] == {"kind": "pay"}
    assert await find(api, kb, "salary", groups=["it"], filter={"kind": "pay"}) == ["secret.txt"]


async def test_an_agent_has_its_own_way_to_search(api: Client, user: str) -> None:
    kb = await base(api, DOCS)
    use = {"filter": {"team": "sales"}, "filter_fields": ["year"], "passages": 1, "search": "words"}
    agent = await make_agent(api, tools=["search_knowledge"], knowledge_base_ids=[kb], knowledge=use)
    h = api.as_(user)
    one = (await api.ask(h, 'use search_knowledge {"query": "pen costs"}', agent["slug"]))["output"]
    assert ("three" in one or "four" in one) and "five" not in one
    r = await api.ask(
        h, 'use search_knowledge {"query": "pen", "filter": {"year": {"gte": 2025}}}', agent["slug"]
    )
    assert "four" in r["output"] and "five" not in r["output"]  # the filter of the agent always counts
    r = await api.ask(
        h, 'use search_knowledge {"query": "pen", "filter": {"team": "it\\u0027s"}}', agent["slug"]
    )
    assert "cannot be filtered by team" in r["output"]


async def test_what_a_knowledge_base_stores(api: Client) -> None:
    kb = await base(
        api, {"a.txt": ("the pen costs three euros", {})}, search={"search": "words", "language": "english"}
    )
    other_form = (
        "cost" if api.c.engine.dialect.name == "postgresql" else "costs"
    )  # only PostgreSQL knows languages
    assert await find(api, kb, other_form) == ["a.txt"]
    r = await api.http.post(
        f"/v1/knowledge-bases/{kb}/search",
        headers=api.admin,
        json={"query": "pen", "options": {"search": "vector"}},
    )
    assert r.status_code == 422 and "not indexed" in r.text


async def test_without_the_embedding_service_the_words_still_count(
    api: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb = await base(api, DOCS)

    async def down(*_: Any, **__: Any) -> Any:
        raise ConnectionError

    monkeypatch.setattr(api.c.knowledge._embedder, "embed", down)
    assert "a24.txt" in await find(api, kb, "three euros")


async def test_neighbours_and_a_limit_for_one_document(api: Client) -> None:
    text = "\n\n".join(
        f"Part {i} is about {w}. " + "filler words here. " * 9
        for i, w in enumerate(["cats", "dogs", "birds", "fish", "mice"])
    )
    kb = await base(
        api,
        {"long.txt": (text, {}), "other.txt": ("a note about birds", {})},
        chunks={"size": 220, "overlap": 40},
    )
    how = {"search": "words", "per_document": 1, "neighbours": 1}
    r = await api.http.post(
        f"/v1/knowledge-bases/{kb}/search", headers=api.admin, json={"query": "birds", "options": how}
    )
    long = next(h["text"] for h in r.json()["data"] if h["source"].startswith("long"))
    assert "dogs" in long and "birds" in long and "fish" in long and "cats" not in long and "mice" not in long
    assert long.count("is about birds") == 1
    r = await api.http.post(
        f"/v1/knowledge-bases/{kb}/search",
        headers=api.admin,
        json={"query": "filler", "options": how | {"neighbours": 0}},
    )
    assert len(r.json()["data"]) == 1


async def test_the_search_is_measured(
    api: Client, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from wallet_assistant.evals.search import evaluate_search

    await base(api, DOCS)
    (tmp_path / "q.yaml").write_text("""
knowledge_bases: [k]
ways: {words: {search: words}}
questions:
  - {question: four euros, document: a25.txt, contains: FOUR}
  - {question: pen, document: a24.txt, filter: {year: 2024}}
  - {question: pen, document: absent.txt}
""")
    knowledge, asked, report = api.c.knowledge, tmp_path / "q.yaml", tmp_path / "r.json"
    assert not await evaluate_search(api.c.uow, knowledge, asked, 0.9, report)
    assert await evaluate_search(api.c.uow, knowledge, asked, 0.6, None)
    words = json.loads(report.read_text())["words"]
    assert words["found_first"] == words["found"] == pytest.approx(2 / 3) == words["mrr"]
    assert "not found: pen" in capsys.readouterr().out


def test_scores_are_added_up() -> None:
    def hits(**scores: float) -> list[SearchHit]:
        return [SearchHit(k, k, "", v) for k, v in scores.items()]

    meaning, words = hits(a=0.9, b=0.88, c=0.1), hits(b=30.0, a=2.0)
    assert [h.text for h in scored((meaning, 0.5), (words, 0.5))] == ["b", "a", "c"]
    assert scored((meaning, 1), (words, 0))[0].text == "a" and scored((hits(a=1.0), 1))[0].score == 1
