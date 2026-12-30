"""The same behaviour from every event bus, against the real service."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Any

import pytest

from tests.conftest import KEY
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.registry import ADAPTERS, load
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.config.settings import EventBusSettings
from wallet_assistant.domain.models import new_id

pytestmark = [pytest.mark.contract, pytest.mark.timeout(300)]


@pytest.fixture(scope="module", params=list(ADAPTERS["eventbus"]))
def server(request: Any) -> Any:
    """Name and address."""
    name = request.param
    variable = os.environ.get(f"TEST_{name.upper()}_URL")
    if name == "postgres":
        yield name, request.getfixturevalue("database_url")
    elif name in ("redis", "nats"):
        yield name, request.getfixturevalue(f"{name}_url")
    elif variable or name in ("memory", "sqlite"):
        yield (
            name,
            variable
            or (str(request.getfixturevalue("tmp_path_factory").mktemp("bus")) if name == "sqlite" else ""),
        )
    elif name == "rabbitmq":
        from tests.contract.containers import http_service

        with http_service("rabbitmq:4.4.2-management-alpine", 5672, "/", extra_ports=(15672,)) as url:
            yield name, url.replace("http://", "amqp://guest:guest@") + "/"
    elif name == "kafka":
        from tests.contract.containers import kafka

        with kafka() as url:
            yield name, url


@asynccontextmanager
async def bus(server: Any, topic: str) -> Any:
    name, url = server
    settings, args, engine = (
        EventBusSettings(backend=name, url=url or "none", topic=topic, path=url),
        list[Any](),
        None,
    )
    if name == "redis":
        from redis.asyncio import Redis

        args = [Redis.from_url(url, max_connections=10_000)]  # as in bootstrap.py
    if name == "postgres":
        from wallet_assistant.adapters.persistence.dialect import make_engine

        engine = make_engine(url, 5)
        args = [engine]
    b = load("eventbus", name)(settings, Cipher(KEY), *args)
    await b.start()
    try:
        yield b
    finally:
        await b.close()
        if engine:
            await engine.dispose()


async def take(b: Any, channel: str, count: int, after: str | None = None) -> list[RunEvent]:
    out = list[RunEvent]()
    async with asyncio.timeout(20):
        async for e in b.subscribe(channel, after):
            if e:
                out.append(e)
            if len(out) == count:
                break
    return out


async def test_replay_follow_and_forget(server: Any) -> None:
    topic, one, two = f"t-{new_id()}", new_id(), new_id()
    async with bus(server, topic) as b:
        assert await b.last_id(one) is None
        ids = [await b.publish(one, RunEvent("token", {"text": f"ü{i}"})) for i in range(3)]
        await b.publish(two, RunEvent("token", {"text": "other"}))
        seen = await take(b, one, 3)
        assert [e.data["text"] for e in seen] == ["ü0", "ü1", "ü2"] and [e.id for e in seen] == ids
        assert [e.id for e in await take(b, one, 1, ids[1])] == ids[2:] and await b.last_id(one) == ids[2]
        assert (await take(b, one, 1, "not an id"))[0].id == ids[0]

        waiting = asyncio.create_task(take(b, one, 2, ids[2]))
        await asyncio.sleep(0.3)
        for i in range(2):
            await b.publish(one, RunEvent("done", {"n": i}))
        assert [e.data["n"] for e in await waiting] == [0, 1]

        await b.forget([one])
        async with asyncio.timeout(10):
            while await b.last_id(one):
                await asyncio.sleep(0.05)
        async with asyncio.timeout(10):
            async for e in b.subscribe(one):
                assert e is None  # says so when there is nothing, so that the caller can look at the run
                break
        assert len(await take(b, two, 1)) == 1
        await b.ping()


async def test_another_process_sees_everything(server: Any) -> None:
    if server[0] == "memory":
        pytest.skip("one process only")
    topic, channel = f"t-{new_id()}", new_id()
    async with bus(server, topic) as worker:
        first = await worker.publish(channel, RunEvent("token", {"n": 0}))
        async with bus(server, topic) as api:  # started later, and has the past all the same
            assert await api.last_id(channel) == first
            following = asyncio.create_task(take(api, channel, 201))
            await asyncio.gather(
                *(worker.publish(channel, RunEvent("token", {"n": i})) for i in range(1, 201))
            )
            got = await following
            assert sorted(e.data["n"] for e in got) == list(range(201)) and len({e.id for e in got}) == 201
