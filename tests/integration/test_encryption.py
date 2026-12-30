"""Everything that is encrypted stays readable while the key changes, and does not need the old one afterwards."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import EMAIL, KEY, Client, running
from tests.integration.test_api import make_agent
from wallet_assistant import cli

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
