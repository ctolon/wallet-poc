"""Encrypts everything that is stored again with the current key, while the application goes on working.

It can be stopped and started again: what has the current key already is left alone.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.files import TEMPORARY, write_file
from wallet_assistant.adapters.persistence.agent_folder import SEALED, AgentFolder
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.dialect import beside, is_sqlite, make_engine
from wallet_assistant.adapters.persistence.flow_checkpoints import rotate_flows
from wallet_assistant.adapters.persistence.tables import STATE_FILE, STATE_TABLES, artifacts, files, metadata
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.errors import NotFound

BATCH = 200


async def rotate(
    s: Settings, engine: AsyncEngine, cipher: Cipher, storage: Any = None
) -> AsyncIterator[tuple[str, int]]:
    """Yields the name of every place and how many values were encrypted again there."""
    if not cipher.name:
        raise ValueError("security.encryption_key is not set")
    for table in metadata.sorted_tables:
        for column in (c for c in table.c if c.info.get("encrypted")):
            yield f"{table.name}.{column.name}", await _column(engine, cipher, table, column)
        for column in (
            c for c in table.c if c.info.get("sealed")
        ):  # JSON, or one encrypted text in its place
            yield f"{table.name}.{column.name}", await _column(engine, cipher, table, column, quoted=True)
    root, apart = Path(s.persistence.path), dict[str, str]()
    if is_sqlite(url := s.database.url.get_secret_value()):  # there the steps have a file of their own
        apart["the second file"] = beside(url)
    if (root / STATE_FILE).exists():
        apart[STATE_FILE] = f"sqlite:///{root / STATE_FILE}"
    for place, address in apart.items():
        steps = make_engine(address, 1)
        try:
            for table in STATE_TABLES:
                yield f"{table.name}.content in {place}", await _column(steps, cipher, table, table.c.content)
        finally:
            await steps.dispose()
    if storage:
        yield "uploaded files", await _uploads(engine, storage)
    if s.persistence.encrypt_files:
        yield "files of agents", await asyncio.to_thread(_files, root / "agents", _agent_file(cipher))
    if s.persistence.checkpoints == "filesystem":
        yield "steps of conversations", await asyncio.to_thread(_files, root / "checkpoints", _step(cipher))
    async for name, done in rotate_flows(s, cipher):
        yield name, done


async def _column(
    engine: AsyncEngine, cipher: Cipher, table: sa.Table, column: sa.Column[Any], quoted: bool = False
) -> int:
    done, last, id_ = 0, None, table.c.id
    stored: Any = sa.cast(column, sa.Text) if quoted else column
    old = (
        sa.and_(stored.like('"e:%'), stored.not_like(f'"e:{cipher.name}:%'))
        if quoted
        else sa.and_(column.is_not(None), column.not_like(f"e:{cipher.name}:%"))
    )
    while True:
        query = sa.select(id_, stored).where(old).order_by(id_).limit(BATCH)
        async with engine.connect() as c:
            rows = (await c.execute(query if last is None else query.where(id_ > last))).all()
        if not rows:
            return done
        async with engine.begin() as c:
            for id, value in rows:
                # Only if nobody has written it in the meantime; what is written now has the new key anyway.
                change = (
                    sa.update(table)
                    .where(id_ == id, stored == value)
                    .values(
                        {column.name: cipher.encrypt(cipher.decrypt(json.loads(value) if quoted else value))}
                    )
                )
                done += (await c.execute(change)).rowcount
        last = rows[-1][0]


async def _uploads(engine: AsyncEngine, storage: Any) -> int:
    done = 0
    async with engine.connect() as c:
        # as `storage_key` in domain/models.py
        keys = [
            f"{folder}/{id}"
            for folder, table in (("files", files), ("artifacts", artifacts))
            for id in (await c.execute(sa.select(table.c.id))).scalars()
        ]
    for key in keys:
        try:
            done += await storage.renew(key)
        except NotFound:  # deleted in the meantime, or its upload never ended
            continue
    return done


def _files(root: Path, again: Callable[[Path, bytes], bytes | None]) -> int:
    done = 0
    for file in root.rglob("*"):
        if (
            file.is_file()
            and not file.name.startswith(TEMPORARY)
            and (new := again(file, file.read_bytes())) is not None
        ):
            write_file(file, new)
            done += 1
    return done


def _agent_file(cipher: Cipher) -> Callable[[Path, bytes], bytes | None]:
    folder = AgentFolder(Path(), cipher)

    def again(_: Path, data: bytes) -> bytes | None:
        current = data.startswith(SEALED) and data.partition(b"\n")[2].startswith(
            f"e:{cipher.name}:".encode()
        )
        return None if current else folder.sealed(folder.opened(data))

    return again


def _step(cipher: Cipher) -> Callable[[Path, bytes], bytes | None]:
    def again(file: Path, data: bytes) -> bytes | None:
        head, line, value = data.rpartition(b"\n") if file.suffix == ".step" else (b"", b"", data)
        if value.startswith(f"e:{cipher.name}:".encode()):
            return None
        return head + line + cipher.encrypt(cipher.decrypt(value.decode())).encode()

    return again
