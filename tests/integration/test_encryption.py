"""Everything that is encrypted stays readable while the key changes, and does not need the old one afterwards."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import EMAIL, KEY, Client, running
from tests.integration.test_api import make_agent
from wallet_assistant import cli
from wallet_assistant.domain.models import new_id

NEW = base64.b64encode(b"n" * 32).decode()


@pytest.mark.parametrize("state", ["as configured", "sqlite"])
async def test_the_key_can_be_changed(
    make_settings: Any, state: str, user: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    base = make_settings(storage={"backend": "filesystem", "path": str(tmp_path)})
    if state == "sqlite":
        own = {"checkpoints": "sqlite", "agent_files": "sqlite", "path": str(tmp_path / "state")}
        base = base.model_copy(update={"persistence": type(base.persistence)(**own)})

    def using(key: str, *old: str) -> Any:
        return base.model_copy(
            update={"security": type(base.security)(encryption_key=key, old_encryption_keys=list(old))}
        )

    async def rotated(settings: Any) -> str:
        monkeypatch.setattr(cli, "get_settings", lambda: settings)
        await cli.rotate_key()
        return capsys.readouterr().out

    async with running(using(KEY), worker=False) as api:
        h = api.as_(user)
        first = await api.ask(h, "remember that I like tea")
        waiting = await api.ask(h, f'Send {EMAIL} the message "hello"')
        assert waiting["status"] == "interrupted"
        keeper = await make_agent(api, files="persistent", long_term_memory=True)
        await api.ask(h, "write file /memories/AGENTS.md likes tea", keeper["slug"])
        file = (
            await api.http.post(
                "/v1/files", headers=h, files={"file": ("a.txt", b"very private", "text/plain")}
            )
        ).json()["id"]
    assert all(b"private" not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())

    async def readable(api: Client) -> None:
        run = (await api.http.get(f"/v1/runs/{first['id']}", headers=h)).json()
        assert run["output"] == first["output"]
        said = (await api.http.get(f"/v1/threads/{first['thread_id']}/messages", headers=h)).text
        assert "I like tea" in said
        assert "likes tea" in str(
            (await api.http.post("/v1/privacy/export", headers=h)).json()["agent_files"]
        )
        assert (await api.http.get(f"/v1/files/{file}/content", headers=h)).content == b"very private"

    async with running(using(NEW, KEY), worker=False) as api:  # both are known: nothing has to stop
        await readable(api)
        later = await api.ask(h, "hello", thread_id=first["thread_id"])
        assert later["status"] == "succeeded"
    out = await rotated(using(NEW, KEY))
    assert "runs.input" in out
    again = await rotated(using(NEW, KEY))
    assert all(line.split()[0] == "0" for line in again.splitlines()[:-1]), again  # nothing is left
    async with running(using(NEW), worker=False) as api:  # the old key is gone
        await readable(api)
        decisions = [{"approval_id": a["id"], "type": "approve"} for a in waiting["approvals"]]
        r = await api.http.post(
            f"/v1/runs/{waiting['id']}/resume", headers=h, json={"decisions": decisions, "mode": "wait"}
        )
        assert r.json()["status"] == "succeeded", r.text
    await rotated(using(KEY, NEW))  # the other tests of this process use the same database


async def test_passages_can_be_encrypted(make_settings: Any, user: str) -> None:
    import sqlalchemy as sa

    text = "The transfer fee is 8 euros."
    async with running(
        make_settings(knowledge={"search": "vector", "encrypt_passages": True}, vector={"backend": "memory"})
    ) as api:
        refused = await api.http.post(
            "/v1/knowledge-bases", headers=api.admin, json={"name": "k", "search": {"search": "words"}}
        )
        assert refused.status_code == 422 and "encrypt_passages" in refused.text
        kb = (await api.http.post("/v1/knowledge-bases", headers=api.admin, json={"name": "k"})).json()["id"]
        f = (
            await api.http.post("/v1/files", headers=api.admin, files={"file": ("fees.md", text.encode())})
        ).json()
        d = (
            await api.http.post(
                f"/v1/knowledge-bases/{kb}/documents", headers=api.admin, json={"file_id": f["id"]}
            )
        ).json()
        async with asyncio.timeout(10):
            while (
                await api.http.get(f"/v1/knowledge-bases/{kb}/documents/{d['id']}", headers=api.admin)
            ).json()["status"] != "ready":
                await asyncio.sleep(0.05)
        vectors = api.c.knowledge._vectors
        any_vector = [0.1] * api.c.knowledge._embedder.dimensions
        [stored] = await vectors._inner.search([kb], any_vector, 5)
        assert stored.text.startswith("e:") and stored.source.startswith("e:")
        assert [(h.text, h.source) for h in await vectors.search([kb], any_vector, 5)] == [(text, "fees.md")]

        config = {"system_prompt": "x", "tools": ["search_knowledge"], "knowledge_base_ids": [kb]}
        slug = f"kb-{new_id()}"
        await api.http.post(
            "/v1/agents", headers=api.admin, json={"slug": slug, "name": "kb", "config": config}
        )
        run = await api.ask(api.as_(user), "What is the transfer fee?", slug)
        assert run["sources"][0]["text"] == text
        async with api.c.engine.connect() as c:
            kept = (
                await c.execute(
                    sa.text("SELECT CAST(sources AS TEXT) FROM runs WHERE id = :id"), {"id": run["id"]}
                )
            ).scalar_one()
        assert "euros" not in kept and kept.startswith('"e:')

        from tests.conftest import KEY
        from wallet_assistant.adapters.persistence.crypto import Cipher
        from wallet_assistant.adapters.persistence.rotate import _column
        from wallet_assistant.adapters.persistence.tables import runs

        new = Cipher("bm5ubm5ubm5ubm5ubm5ubm5ubm5ubm5ubm5ubm5ubm4=", [KEY])
        async with api.c.engine.connect() as c:
            before = (
                await c.execute(
                    sa.select(runs.c.id, runs.c.sources).where(sa.cast(runs.c.sources, sa.Text).like('"e:%'))
                )
            ).all()
        assert await _column(api.c.engine, new, runs, runs.c.sources, quoted=True) >= 1
        async with api.c.engine.begin() as c:
            changed = (await c.execute(sa.select(runs.c.sources).where(runs.c.id == run["id"]))).scalar_one()
            assert changed.startswith(f"e:{new.name}:") and new.decrypt(changed)[0]["text"] == text
            for id, value in before:  # the other tests have the first key
                await c.execute(sa.update(runs).where(runs.c.id == id).values(sources=value))
