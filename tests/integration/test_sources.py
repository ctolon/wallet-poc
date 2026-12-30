"""Knowledge bases that follow a place outside."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import Client, running
from wallet_assistant.adapters.documents import sources
from wallet_assistant.config.settings import DocumentSourceSettings, KnowledgeSettings


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "policies").mkdir()
    (tmp_path / "policies/returns.md").write_text("# Returns\n\nReturns are free for 30 days.")
    (tmp_path / "prices.csv").write_text("Product,Price\nPen,3\n")
    (tmp_path / "logo.svg").write_text("<svg/>")
    return tmp_path


@pytest.fixture
async def synced(make_settings: Any, folder: Path) -> AsyncIterator[Client]:
    name = f"Company {folder.name}"
    source = DocumentSourceSettings(
        type="filesystem", path=str(folder), knowledge_base=name, every_minutes=0, exclude=["*.tmp"]
    )
    async with running(make_settings(knowledge=KnowledgeSettings(sources={folder.name: source}))) as api:
        yield api


async def sync(api: Client, name: str) -> dict[str, Any]:
    reply = await api.http.post(f"/v1/document-sources/{name}/sync", headers=api.admin)
    assert reply.status_code == 202, reply.text
    async with asyncio.timeout(20):
        while True:
            found = (await api.http.get("/v1/document-sources", headers=api.admin)).json()["data"]
            one = next(s for s in found if s["name"] == name)
            if one["status"] in ("ready", "failed"):
                break
            await asyncio.sleep(0.05)
        while one["knowledge_base_id"] and any(
            d["status"] in ("queued", "running") for d in await documents(api, one)
        ):
            await asyncio.sleep(0.05)
    return one


async def documents(api: Client, source: dict[str, Any]) -> list[dict[str, Any]]:
    return (
        await api.http.get(f"/v1/knowledge-bases/{source['knowledge_base_id']}/documents", headers=api.admin)
    ).json()["data"]


async def found(api: Client, source: dict[str, Any], query: str) -> list[str]:
    reply = await api.http.post(
        f"/v1/knowledge-bases/{source['knowledge_base_id']}/search", headers=api.admin, json={"query": query}
    )
    return [h["text"] for h in reply.json()["data"]]


async def test_a_source_brings_changes_and_deletions(synced: Client, folder: Path) -> None:
    one = await sync(synced, folder.name)
    assert one["status"] == "ready" and one["counts"] == {
        "added": 2,
        "updated": 0,
        "removed": 0,
        "unchanged": 0,
        "skipped": 1,
    }
    assert one["problems"][0].startswith("logo.svg: unsupported file type")
    before = {d["path"]: d for d in await documents(synced, one)}
    assert set(before) == {"policies/returns.md", "prices.csv"} and {
        d["status"] for d in before.values()
    } == {"ready"}
    assert any("30 days" in t for t in await found(synced, one, "free returns"))

    (folder / "policies/returns.md").write_text("# Returns\n\nReturns are free for 14 days only.")
    (folder / "prices.csv").unlink()
    two = await sync(synced, folder.name)
    assert (two["counts"]["updated"], two["counts"]["removed"], two["counts"]["added"]) == (1, 1, 0)
    after = await documents(synced, two)
    assert [d["id"] for d in after] == [before["policies/returns.md"]["id"]]
    texts = await found(synced, two, "free returns pen price")
    assert any("14 days" in t for t in texts) and not any("30 days" in t or "Pen" in t for t in texts)
    async with synced.c.uow() as uow:  # the content of what is gone is gone as well
        assert not await uow.files.find(id=[d["file_id"] for d in before.values()])

    assert (await sync(synced, folder.name))["counts"]["unchanged"] == 1
    gone = await synced.http.delete(
        f"/v1/knowledge-bases/{two['knowledge_base_id']}/documents/{after[0]['id']}", headers=synced.admin
    )
    assert gone.status_code == 409


async def test_a_place_that_is_gone_or_empty_deletes_nothing(synced: Client, folder: Path) -> None:
    await sync(synced, folder.name)
    for file in (folder / "policies/returns.md", folder / "prices.csv", folder / "logo.svg"):
        file.rename(folder.parent / f"{folder.name}-{file.name}")
    one = await sync(synced, folder.name)
    assert (
        one["status"] == "failed"
        and "nothing was deleted" in one["error"]
        and len(await documents(synced, one)) == 2
    )
    (folder / "policies").rmdir()
    folder.rmdir()
    two = await sync(synced, folder.name)
    assert (
        two["status"] == "failed"
        and "there is no folder" in two["error"]
        and len(await documents(synced, two)) == 2
    )


async def test_sources_start_when_due_and_only_one_worker_takes_them(synced: Client, folder: Path) -> None:
    c = synced.c
    assert (await synced.http.post("/v1/document-sources/nope/sync", headers=synced.admin)).status_code == 404
    assert (
        await synced.http.post(f"/v1/document-sources/{folder.name}/sync", headers=synced.as_("u"))
    ).status_code == 403
    assert await c.sources.start_due() == 0  # every_minutes is 0
    c.runtime.settings.knowledge.sources[folder.name].every_minutes = 5
    assert sum(await asyncio.gather(*(c.sources.start_due() for _ in range(3)))) == 1
    async with asyncio.timeout(20):
        while (await c.sources.list())[0].last_sync_at is None:
            await asyncio.sleep(0.05)
    assert await c.sources.start_due() == 0


# --- the kinds of sources, against answers in the form of the real services ---


def settings(**kw: Any) -> DocumentSourceSettings:
    return DocumentSourceSettings(knowledge_base="k", **kw)


async def test_github_and_gitlab_list_by_blob() -> None:
    def github(r: httpx.Request) -> httpx.Response:
        if "/git/trees/" in r.url.path:
            tree = [
                {"path": "docs", "type": "tree", "sha": "t"},
                {"path": "docs/a.md", "type": "blob", "sha": "s1", "size": 3},
                {"path": "x.md", "type": "blob", "sha": "s2"},
            ]
            return httpx.Response(200, json={"tree": tree, "truncated": r.url.path.endswith("huge")})
        assert (
            r.url.path.endswith("/git/blobs/s1") and r.headers["accept"] == "application/vnd.github.raw+json"
        )
        return httpx.Response(200, content=b"abc")

    hub = sources.GitHubDocuments(
        settings(type="github", repository="o/r", path="docs"), httpx.MockTransport(github)
    )
    (file,) = await hub.files()
    assert (file.path, file.version) == ("a.md", "s1") and await hub.read(file) == b"abc"
    huge = sources.GitHubDocuments(
        settings(type="github", repository="o/r", ref="huge"), httpx.MockTransport(github)
    )
    with pytest.raises(RuntimeError, match="too large"):
        await huge.files()

    def gitlab(r: httpx.Request) -> httpx.Response:
        assert "/projects/g%2Fp/" in str(r.url)
        if r.url.path.endswith("/raw"):
            return httpx.Response(200, content=b"abc")
        page = r.url.params["page"]
        return httpx.Response(
            200,
            json=[{"path": f"docs/{page}.md", "type": "blob", "id": page}],
            headers={"x-next-page": "2" if page == "1" else ""},
        )

    lab = sources.GitLabDocuments(
        settings(type="gitlab", repository="g/p", path="docs"), httpx.MockTransport(gitlab)
    )
    files = await lab.files()
    assert [f.path for f in files] == ["1.md", "2.md"] and await lab.read(files[0]) == b"abc"


async def test_google_drive_walks_folders_and_exports_documents() -> None:
    class Key:
        valid, token = True, "t"

    def drive(r: httpx.Request) -> httpx.Response:
        assert r.headers["authorization"] == "Bearer t"
        if r.url.path.endswith("/export"):
            return httpx.Response(200, content=r.url.params["mimeType"][-8:].encode())
        if r.url.path.endswith("/f1"):
            return httpx.Response(200, content=b"pdf")
        if "'root'" in r.url.params["q"]:
            more = {
                "id": "f1",
                "name": "a.pdf",
                "mimeType": "application/pdf",
                "md5Checksum": "m1",
                "modifiedTime": "x",
                "size": "3",
            }
            sub = {
                "id": "d1",
                "name": "Sub",
                "mimeType": "application/vnd.google-apps.folder",
                "modifiedTime": "x",
            }
            return httpx.Response(
                200,
                json={"files": [sub]}
                | ({"nextPageToken": "2"} if "pageToken" not in r.url.params else {"files": [more]}),
            )
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "g1",
                        "name": "Plan",
                        "mimeType": "application/vnd.google-apps.document",
                        "modifiedTime": "2026",
                    }
                ]
            },
        )

    s = settings(type="google_drive", path="root", credentials="{}")
    source = sources.GoogleDriveDocuments(s, httpx.MockTransport(drive), Key())
    files = {f.path: f for f in await source.files()}
    assert {p: f.version for p, f in files.items()} == {"a.pdf": "m1", "Sub/Plan.docx": "2026"}
    assert (
        await source.read(files["a.pdf"]) == b"pdf"
        and await source.read(files["Sub/Plan.docx"]) == b"document"
    )


async def test_web_pages_stay_on_the_hosts_in_the_settings() -> None:
    site = {
        "/sitemap.xml": '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://d.test/s2.xml</loc></sitemap></sitemapindex>',
        "/s2.xml": '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://d.test/a</loc><lastmod>2026-01-01</lastmod></url>'
        "<url><loc>https://d.test/b.pdf</loc></url><url><loc>https://evil.test/c</loc></url><url><loc>https://d.test/gone</loc></url></urlset>",
        "/a": "<h1>A</h1>",
        "/b.pdf": "%PDF",
    }

    def web(r: httpx.Request) -> httpx.Response:
        assert r.url.host == "d.test"
        if r.url.path == "/moved":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
        return httpx.Response(200, text=site[r.url.path]) if r.url.path in site else httpx.Response(404)

    source = sources.WebDocuments(
        settings(type="web", sitemaps=["https://d.test/sitemap.xml"]), httpx.MockTransport(web)
    )
    files = {f.path: f for f in await source.files()}
    assert set(files) == {"d.test/a.html", "d.test/b.pdf"} and files["d.test/a.html"].version == "2026-01-01"
    assert (
        await source.read(files["d.test/a.html"]) == b"<h1>A</h1>"
        and await source.read(files["d.test/b.pdf"]) == b"%PDF"
    )
    moved = sources.WebDocuments(
        settings(type="web", urls=["https://d.test/moved"]), httpx.MockTransport(web)
    )
    with pytest.raises(RuntimeError, match="another host"):
        await moved.files()


async def test_a_kind_of_your_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "CONNECTORS", dict(sources.CONNECTORS))
    sources.connector("wiki")(lambda s: ("wiki", s.options["space"]))
    assert sources.connect(settings(type="wiki", options={"space": "HR"})) == ("wiki", "HR")
    with pytest.raises(RuntimeError, match="there are: filesystem, github"):
        sources.connect(settings(type="other"))


def test_a_source_says_what_it_needs() -> None:
    for kw in ({"type": "s3"}, {"type": "web"}, {"type": "google_drive", "path": "x"}, {"type": "github"}):
        with pytest.raises(ValueError, match="needs"):
            settings(**kw)
    assert json.loads(settings(type="web", urls=["https://d.test"]).model_dump_json())["every_minutes"] == 60
