"""Files, indexing, search and reranking."""

from __future__ import annotations

import asyncio
import io
from datetime import timedelta
from typing import Any

import httpx
import pytest

from tests.conftest import IBAN, Client, running
from tests.integration.test_api import make_agent
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.domain.models import Document, Principal, new_id, now


def docx(text: str) -> bytes:
    from docx import Document

    out, d = io.BytesIO(), Document()
    d.add_paragraph(text)
    d.save(out)
    return out.getvalue()


async def indexed(api: Client, text: str) -> str:
    """A knowledge base `base` with the document fees.txt, ready for use."""
    kb = (await api.http.post("/v1/knowledge-bases", headers=api.admin, json={"name": "base"})).json()["id"]
    url = f"/v1/knowledge-bases/{kb}/documents"
    f = (
        await api.http.post("/v1/files", headers=api.admin, files={"file": ("fees.txt", text.encode())})
    ).json()
    await api.http.post(url, headers=api.admin, json={"file_id": f["id"]})
    async with asyncio.timeout(10):
        while (await api.http.get(url, headers=api.admin)).json()["data"][0]["status"] != "ready":
            await asyncio.sleep(0.05)
    return kb


async def test_documents_are_indexed_and_used_in_answers(api: Client, user: str) -> None:
    http, h = api.http, api.admin
    kb = (await http.post("/v1/knowledge-bases", headers=h, json={"name": "Fees"})).json()["id"]
    other = (await http.post("/v1/knowledge-bases", headers=h, json={"name": "Other"})).json()["id"]
    ids = []
    for name, data in (
        ("fees.txt", b"The transfer fee is 8 euros."),
        ("card.docx", docx("The yearly card fee is 500 euros.")),
    ):
        f = (await http.post("/v1/files", headers=h, files={"file": (name, data)})).json()
        ids.append(
            (
                await http.post(f"/v1/knowledge-bases/{kb}/documents", headers=h, json={"file_id": f["id"]})
            ).json()["id"]
        )
    async with asyncio.timeout(10):
        while {
            d["status"]
            for d in (await http.get(f"/v1/knowledge-bases/{kb}/documents", headers=h)).json()["data"]
        } != {"ready"}:
            await asyncio.sleep(0.05)
    hits = (
        await http.post(f"/v1/knowledge-bases/{kb}/search", headers=h, json={"query": "transfer fee"})
    ).json()["data"]
    assert hits[0]["source"] == "fees.txt"
    assert (
        await http.post(f"/v1/knowledge-bases/{other}/search", headers=h, json={"query": "transfer fee"})
    ).json()["data"] == []
    agent = await make_agent(api, tools=["search_knowledge"], knowledge_base_ids=[kb])
    assert "8 euros" in (await api.ask(api.as_(user), "What is the transfer fee?", agent["slug"]))["output"]
    await http.delete(f"/v1/knowledge-bases/{kb}/documents/{ids[0]}", headers=h)
    hits = (
        await http.post(f"/v1/knowledge-bases/{kb}/search", headers=h, json={"query": "transfer fee"})
    ).json()["data"]
    assert {x["source"] for x in hits} == {"card.docx"}


async def test_files_are_private_and_checked(api: Client, user: str) -> None:
    http, mine = api.http, api.as_(user)
    f = (await http.post("/v1/files", headers=mine, files={"file": ("../../etc/not.txt", b"gizli")})).json()
    assert f["filename"] == "not.txt"
    got = await http.get(f"/v1/files/{f['id']}/content", headers=mine)
    assert got.content == b"gizli" and got.headers["content-disposition"].startswith("attachment")
    for other in (api.as_("someone"), api.admin):
        assert (await http.get(f"/v1/files/{f['id']}/content", headers=other)).status_code == 404
    kb = (await http.post("/v1/knowledge-bases", headers=api.admin, json={"name": "x"})).json()["id"]
    own = {**api.admin, "X-User-Id": user}  # even an administrator cannot publish a user's file
    assert (
        await http.post(f"/v1/knowledge-bases/{kb}/documents", headers=own, json={"file_id": f["id"]})
    ).status_code == 403
    for name, data in (("x.exe", b"MZ"), ("x.pdf", b"not a pdf"), ("empty.txt", b"")):
        assert (await http.post("/v1/files", headers=mine, files={"file": (name, data)})).status_code == 422
    assert (
        await http.post("/v1/files", headers=mine, files={"file": ("big.txt", b"x" * (20 * 2**20 + 1))})
    ).status_code == 413


async def test_answers_name_their_sources_and_reranking_reorders(make_settings: Any, user: str) -> None:
    from wallet_assistant.application.ports import SearchHit

    async with running(make_settings()) as api:
        kb = (await api.http.post("/v1/knowledge-bases", headers=api.admin, json={"name": "k"})).json()["id"]
        text = b"The transfer fee is 8 euros."
        f = (await api.http.post("/v1/files", headers=api.admin, files={"file": ("ucret.md", text)})).json()
        d = (await api.http.post(f"/v1/knowledge-bases/{kb}/documents", headers=api.admin, json={"file_id": f["id"]})).json()  # fmt: skip
        async with asyncio.timeout(10):
            url = f"/v1/knowledge-bases/{kb}/documents/{d['id']}"
            while (await api.http.get(url, headers=api.admin)).json()["status"] != "ready":
                await asyncio.sleep(0.05)
        slug = f"kb-{new_id()}"
        config = {"system_prompt": "x", "tools": ["search_knowledge"], "knowledge_base_ids": [kb]}
        body = {"slug": slug, "name": "kb", "config": config}
        assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 201
        run = await api.ask(api.as_(user), "What is the transfer fee?", slug)
        assert [(s["source"], s["document_id"]) for s in run["sources"]] == [("ucret.md", d["id"])]

        class Reverse:
            async def rerank(self, query: str, hits: list[SearchHit], limit: int) -> list[SearchHit]:
                raise ConnectionError

        api.c.knowledge._reranker = Reverse()
        assert await api.c.knowledge.search([kb], "Havale", 5)  # a broken reranker does not break search


async def test_http_reranker() -> None:
    from wallet_assistant.adapters.embedding.rerank import HttpReranker
    from wallet_assistant.application.ports import SearchHit
    from wallet_assistant.config.settings import RerankSettings

    sent: list[bytes] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        rows = [{"index": 0, "relevance_score": 0.1}, {"index": 1, "relevance_score": 0.9}]
        return httpx.Response(200, json={"results": rows})

    r = HttpReranker(RerankSettings(url="http://rerank/v1/rerank", model="m"))
    r._http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    hits = [SearchHit("a", "one", "a.md", 0.5), SearchHit("b", "two", "b.md", 0.4)]
    assert [h.text for h in await r.rerank(f"question {IBAN}", hits, 2)] == ["two", "one"]
    assert IBAN.encode() not in sent[0]


async def test_jobs_lost_before_they_are_claimed_are_queued_again(api: Client) -> None:
    from wallet_assistant.domain.models import Document, KnowledgeBase, StoredFile

    async with api.c.uow() as uow:
        kb = await uow.knowledge_bases.add(KnowledgeBase("k"))
        f = await uow.files.add(StoredFile("institution", "a.txt", "text/plain", 1, "x"))
        doc = await uow.documents.add(
            Document(kb.id, f.id, "a.txt", created_at=now() - timedelta(minutes=10))
        )
        await uow.commit()
    await api.c.knowledge.recover()
    async with asyncio.timeout(10):
        while not (await api.c.knowledge.document(kb.id, doc.id)).attempt:
            await asyncio.sleep(0.05)


async def test_erase_can_be_repeated_after_a_storage_failure(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = api.as_(user)
    await api.http.post("/v1/files", headers=h, files={"file": ("a.txt", b"kimlik")})
    storage = api.c.knowledge.storage
    original, calls = storage.delete, []

    async def fails_once(key: str) -> None:
        calls.append(key)
        if len(calls) == 1:
            raise ConnectionError
        await original(key)

    monkeypatch.setattr(storage, "delete", fails_once)
    key = {"Idempotency-Key": new_id()}
    exported = await api.http.post("/v1/privacy/export", headers={**h, **key})
    assert len(exported.json()["files"]) == 1 and "actions" in exported.json()
    assert (await api.http.post("/v1/privacy/erase", headers=h)).status_code == 500
    assert (await api.http.post("/v1/privacy/erase", headers=h)).json()["erased"]["files"] == 1
    # The stored copy of the earlier answer is gone as well.
    again = await api.http.post("/v1/privacy/export", headers={**h, **key})
    assert again.json()["files"] == [] and "idempotent-replayed" not in again.headers


async def test_deleted_document_is_not_searchable(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    k = api.c.knowledge
    p = Principal("t", "t", frozenset({"admin"}))
    kb = await k.create_kb(p, "k", "")
    f = await k.upload(p, "a.txt", ("eski ucret bilgisi. " * 8000).encode())
    async with api.c.uow() as u:
        d = await u.documents.add(Document(kb.id, f.id, "a.txt"))
        await u.commit()
    doc = await k.claim(d.id)
    orig, gate, inside = k._embedder.embed, asyncio.Event(), asyncio.Event()

    async def embed(t, query=False):
        inside.set()
        await gate.wait()
        return await orig(t)

    monkeypatch.setattr(k._embedder, "embed", embed)
    t = asyncio.create_task(k.index(doc))
    await inside.wait()
    await k.delete_document(p, kb.id, d.id)
    gate.set()
    await t
    hits = await k.search([kb.id], "ucret", 5)
    assert hits == [], f"{len(hits)} hits of a deleted document"


# --- search by meaning and by words ---


async def _kb(api: Client, texts: dict[str, str], **body: Any) -> str:
    kb = (
        await api.http.post(
            "/v1/knowledge-bases", headers=api.admin, json={"name": f"k-{new_id()[:8]}", **body}
        )
    ).json()["id"]
    for name, text in texts.items():
        f = (
            await api.http.post("/v1/files", headers=api.admin, files={"file": (name, text.encode())})
        ).json()
        await api.http.post(
            f"/v1/knowledge-bases/{kb}/documents", headers=api.admin, json={"file_id": f["id"]}
        )
    await _all_ready(api, kb)
    return kb


async def _all_ready(api: Client, kb: str) -> list[dict[str, Any]]:
    async with asyncio.timeout(20):
        while True:
            docs = (await api.http.get(f"/v1/knowledge-bases/{kb}/documents", headers=api.admin)).json()[
                "data"
            ]
            if {d["status"] for d in docs} <= {"ready"}:
                return docs
            await asyncio.sleep(0.05)


async def test_an_outage_while_indexing_again_leaves_what_was_there(
    api: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb = await _kb(api, {"pens.txt": "A pen is three euros."})

    async def down(texts: list[str], query: bool = False) -> list[list[float]]:
        raise ConnectionError

    async def found() -> list[Any]:
        return await api.c.knowledge._words.search([kb], "pen euros", 5)

    with monkeypatch.context() as m:
        m.setattr(api.c.knowledge._embedder, "embed", down)
        await api.http.post(f"/v1/knowledge-bases/{kb}/reindex", headers=api.admin)
        async with asyncio.timeout(20):
            while (
                doc := (await api.http.get(f"/v1/knowledge-bases/{kb}/documents", headers=api.admin)).json()[
                    "data"
                ][0]
            )["error"] is None:
                await asyncio.sleep(0.05)
        assert doc["error"] == "ConnectionError" and await found()
        assert await api.c.knowledge._vectors.search([kb], [0.1] * api.c.knowledge._embedder.dimensions, 5)


async def test_words_find_what_the_vectors_miss(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    texts = {f"{n}.txt": f"How to reset the device number {n} and what the lights mean." for n in range(6)}
    kb = await _kb(api, texts | {"errors.txt": "Code E-4711: the pump's filter isn't clean."})
    index = api.c.knowledge._words
    for odd in (
        "E-4711",
        "what does the code E-4711 mean",
        "the pump's \\ filter: (isn't) & ! | <-> * \"clean\"",
    ):
        assert [h.source for h in await index.search([kb], odd, 3)][:1] == ["errors.txt"], odd
    assert await index.search([kb], "&|!'\"()", 3) == [] and await index.search([new_id()], "E-4711", 3) == []

    async def misses(*_: Any) -> list[Any]:
        return []

    monkeypatch.setattr(api.c.knowledge._vectors, "search", misses)
    (hit, *_) = await api.c.knowledge.search([kb], "what does E-4711 mean")
    assert hit.source == "errors.txt" and hit.knowledge_base_id == kb
    monkeypatch.setattr(api.c.runtime.settings.knowledge, "search", "vector")
    assert await api.c.knowledge.search([kb], "what does E-4711 mean") == []


def test_what_both_searches_find_comes_first() -> None:
    from wallet_assistant.application.knowledge import fused
    from wallet_assistant.application.ports import SearchHit

    a, b, c = (SearchHit(x, x, x, 0.9) for x in "abc")
    assert [h.text for h in fused(([a, b], 0.5), ([c, b], 0.5))] == ["b", "a", "c"]


async def test_a_knowledge_base_has_its_own_way_to_cut(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    text = "# Returns\n\n" + "Free for a month. " * 30 + "\n\n# Prices\n\n" + "A pen is three euros. " * 30
    kb = await _kb(api, {"all.md": text}, chunks={"size": 400, "overlap": 0})
    (before,) = await _all_ready(api, kb)
    hits = (
        await api.http.post(
            f"/v1/knowledge-bases/{kb}/search", headers=api.admin, json={"query": "pen euros"}
        )
    ).json()["data"]
    assert hits[0]["source"] == "all.md, Prices" and all(len(h["text"]) <= 400 for h in hits)
    changed = await api.http.patch(
        f"/v1/knowledge-bases/{kb}", headers=api.admin, json={"chunks": {"size": 2000}}
    )
    assert changed.json()["chunks"] == {"size": 2000}
    assert (await api.http.post(f"/v1/knowledge-bases/{kb}/reindex", headers=api.admin)).json() == {
        "documents": 1
    }
    (after,) = await _all_ready(api, kb)
    assert after["id"] == before["id"] and after["chunks"] == 2 < before["chunks"]
    async with api.c.uow() as uow:
        assert len(await uow.documents.find(knowledge_base_id=kb)) == 1
    assert len(await api.c.knowledge._words.search([kb], "pen month", 50)) == 2
    monkeypatch.setattr(api.c.runtime.settings.knowledge, "min_score", 1.0)
    monkeypatch.setattr(api.c.runtime.settings.knowledge, "search", "vector")
    assert await api.c.knowledge.search([kb], "pen euros") == []
    await api.http.delete(f"/v1/knowledge-bases/{kb}", headers=api.admin)
    assert await api.c.knowledge._words.search([kb], "pen month", 50) == []


async def test_documents_read_as_files_are_text_of_strangers(make_settings: Any, user: str) -> None:
    async with running(make_settings(hitl={"policy": "none", "untrusted": ["search_knowledge"]})) as own:
        for files, offered in ((False, True), (True, False)):
            agent = await make_agent(
                own, files="scratch", tools=["send_message"], knowledge_files=files, knowledge_base_ids=[]
            )
            ScriptedChatModel.offered.clear()
            run = await own.c.runs.create(
                Principal("cli", "cli", frozenset({"admin"}), user),
                agent["slug"],
                [{"role": "user", "content": "hello"}],
                ephemeral=True,
            )
            await own.c.runs.start_inline(run.id)
            assert any("send_message" in x for x in ScriptedChatModel.offered) == offered
