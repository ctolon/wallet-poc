"""The application with keys that it makes itself, and the commands around them."""

from __future__ import annotations

import base64
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import KEY, running
from wallet_assistant import cli
from wallet_assistant.adapters.keys.database import DatabaseKeys
from wallet_assistant.adapters.keys.ring import KeyRing

QUICK = {"store": "database", "refresh_seconds": 0.05, "activate_after_seconds": 1}


@pytest.fixture
async def apart(
    make_settings: Any, postgres_server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    """A database of its own: the other tests would not find these keys."""
    import psycopg

    from wallet_assistant.domain.models import new_id

    base = make_settings()
    if base.database.url.get_secret_value().startswith("sqlite:"):
        url = f"sqlite:///{tmp_path}/keys.db"
    else:
        name = f"t_{new_id().replace('-', '')}"
        url = f"{postgres_server.rsplit('/', 1)[0]}/{name}"
        with psycopg.connect(postgres_server, autocommit=True) as c:
            c.execute(f"CREATE DATABASE {name}")
    await cli.migrate(url)

    def make(key: str = KEY, **keys: Any) -> Any:
        s = make_settings(
            database={"url": url, "pool_size": 5}, security={"encryption_key": key, "keys": {**QUICK, **keys}}
        )
        monkeypatch.setattr(cli, "get_settings", lambda: s)
        return s

    yield make
    if not url.startswith("sqlite:"):
        with psycopg.connect(postgres_server, autocommit=True) as c:
            c.execute(f"DROP DATABASE {url.rsplit('/', 1)[1]} WITH (FORCE)")


async def test_from_the_configured_key_to_stored_ones_and_on(apart: Any, user: str, capsys: Any) -> None:
    async with running(apart(store="config"), worker=False) as api:
        h = api.as_(user)
        first = await api.ask(h, "remember that I like tea")
    async with running(apart(), worker=False) as api:
        store = DatabaseKeys(apart())
        time.sleep(max(0, store.all()[0].active_from.timestamp() - time.time()) + 0.05)
        second = await api.ask(h, "hello", thread_id=first["thread_id"])
        assert second["status"] == "succeeded"
        await cli.stored_keys(new=True, rewrap=False)  # while it runs
        assert "waits" in capsys.readouterr().out
        time.sleep(1.1)
        await cli.rotate_key()
        await cli.stored_keys(new=False, rewrap=False)
        states = [line.split()[2] for line in capsys.readouterr().out.splitlines()[-2:]]
        assert states == ["opens", "encrypts"]
        said = (await api.http.get(f"/v1/threads/{first['thread_id']}/messages", headers=h)).text
        assert "I like tea" in said
    master = base64.b64encode(b"m" * 32).decode()
    s = apart(master)
    s.security.old_encryption_keys.append(type(s.security.encryption_key)(KEY))
    await cli.stored_keys(new=False, rewrap=True)
    async with running(apart(master), worker=False) as api:  # the first key of all is gone
        run = (await api.http.get(f"/v1/runs/{first['id']}", headers=h)).json()
        assert run["output"] == first["output"]


async def test_many_first_starts_make_one_key(apart: Any) -> None:
    s = apart()

    def start(_: int) -> str:
        ring = KeyRing(s)
        ring.start()
        ring.close()
        return ring._store.all()[0].name

    with ThreadPoolExecutor(8) as pool:
        assert len(set(pool.map(start, range(8)))) == 1
    assert [k.number for k in DatabaseKeys(s).all()] == [1]
