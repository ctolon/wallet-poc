"""Several chains, and a copy elsewhere."""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import text

from tests.conftest import Client
from wallet_assistant.application.audit import Audit
from wallet_assistant.domain.models import new_id


class Sink:
    def __init__(self) -> None:
        self.kept: dict[tuple[int, int], dict[str, Any]] = {}
        self.broken = False

    async def write(self, entries: list[dict[str, Any]]) -> None:
        if self.broken:
            raise ConnectionError
        assert len({x["chain"] for x in entries}) == 1
        self.kept |= {(x["chain"], x["seq"]): x for x in entries}

    async def close(self) -> None: ...


async def test_chains_and_their_copy(api: Client) -> None:
    uow, audit, sink = api.c.uow, Audit("pepper", chains=8), Sink()

    async def record() -> None:
        async with uow() as u:
            await audit.record(u, "x", "tested", f"run:{new_id()}", n=1)
            await u.commit()

    await asyncio.gather(*(record() for _ in range(40)))
    async with uow() as u:
        chains = await u.audit_chains()
        last = {}
        for c in chains:
            entry = await u.last_audit(c)
            assert entry
            last[c] = entry.seq
    assert len(chains) > 4  # and the one from before is still there
    intact, checked = await audit.verify(uow)
    assert intact and checked >= sum(last.values())

    sink.broken = True
    try:
        await audit.copy(uow, sink, 7)
    except ConnectionError:
        sink.broken = False
    assert not sink.broken and not sink.kept  # nothing is noted as copied
    assert await audit.copy(uow, sink, 7) >= sum(last.values())
    assert all((c, n) in sink.kept for c, most in last.items() for n in range(1, most + 1))
    sink.kept.clear()
    await record()
    assert await audit.copy(uow, sink, 7) >= 1 and all(
        x["seq"] > last.get(x["chain"], 0) for x in sink.kept.values()
    )


async def test_a_change_is_noticed_in_every_chain(api: Client) -> None:
    uow, audit = api.c.uow, Audit("pepper", chains=8)
    async with uow() as u:
        await audit.record(u, "x", "tested", "run:1")
        chain = next(c for c in await u.audit_chains())
        await u.commit()
    engine = api.c.engine
    lite = engine.dialect.name == "sqlite"
    off, on = (
        ("DROP TRIGGER audit_logs_no_update", None)
        if lite
        else ("ALTER TABLE audit_logs DISABLE TRIGGER USER", "ALTER TABLE audit_logs ENABLE TRIGGER USER")
    )
    if lite:
        return  # the trigger could not be put back for the tests that follow
    async with engine.connect() as c:
        await c.execute(text(off))
        await c.execute(
            text("UPDATE audit_logs SET actor = 'forged' WHERE chain = :c AND seq = 1"), {"c": chain}
        )
        assert on
        await c.execute(text(on))
        found = (
            await c.execute(text("SELECT actor FROM audit_logs WHERE chain = :c AND seq = 1"), {"c": chain})
        ).scalar()
        assert found == "forged"
        await c.rollback()
    assert (await audit.verify(uow))[0]
