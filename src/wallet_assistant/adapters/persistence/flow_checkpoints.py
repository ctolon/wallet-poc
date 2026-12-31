"""Where LangGraph keeps the state of flows: a schema of its own in PostgreSQL, else a file or a folder of its own.

Its tables have fixed names, one of which this application or an agent built with LangGraph uses for something else already.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from langgraph.checkpoint.base import BaseCheckpointSaver

from wallet_assistant.adapters.extras import needs
from wallet_assistant.adapters.files import TEMPORARY, write_file
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.dialect import is_sqlite, make_engine
from wallet_assistant.adapters.persistence.langgraph_folder import FolderSaver, renewed
from wallet_assistant.adapters.persistence.langgraph_state import postgres_saver, renewed_tables, serializer
from wallet_assistant.config.settings import Settings

FLOW_FILE, FLOW_FOLDER = "flows.db", "flows"


def flow_file(s: Settings) -> Path | None:
    """The SQLite file with the state of flows, if that is where it is."""
    if s.persistence.checkpoints == "sqlite":
        return Path(s.persistence.path) / FLOW_FILE
    url = s.database.url.get_secret_value()
    return (
        Path(f"{url.removeprefix('sqlite:///')}.flows")
        if s.persistence.checkpoints == "database" and is_sqlite(url)
        else None
    )


def in_schema(s: Settings) -> dict[str, Any]:
    return {
        "autocommit": True,
        "prepare_threshold": 0,
        "options": f"-c search_path={s.flows.checkpoint_schema}",
    }


@asynccontextmanager
async def open_flow_checkpoints(s: Settings, cipher: Cipher) -> AsyncGenerator[BaseCheckpointSaver[Any]]:
    """Encrypts what it writes."""
    serde = serializer(cipher)
    if s.persistence.checkpoints == "filesystem":
        yield FolderSaver(Path(s.persistence.path) / FLOW_FOLDER, serde)
        return
    if file := flow_file(s):
        with needs("flows in SQLite", "sqlite"):
            import aiosqlite
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
        file.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(file, timeout=30) as connection:
            await connection.execute("PRAGMA journal_mode=WAL")
            lite = AsyncSqliteSaver(connection, serde=serde)
            await lite.setup()
            yield lite
        return
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    pool: Any = AsyncConnectionPool(
        s.database.url.get_secret_value(), min_size=1, max_size=s.database.pool_size, open=False, check=AsyncConnectionPool.check_connection,
        kwargs={**in_schema(s), "row_factory": dict_row, "connect_timeout": s.database.connect_timeout},
    )  # fmt: skip
    async with pool:
        yield postgres_saver(pool, serde)


async def make_flow_tables(s: Settings) -> None:
    """Part of `migrate`, so that the application itself needs no right to create tables. The other places make theirs when they are opened."""
    url = s.database.url.get_secret_value()
    if s.persistence.checkpoints != "database" or is_sqlite(url):
        return
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import AsyncConnection, sql
    from psycopg.rows import dict_row

    rows: Any = dict_row
    connection: Any = await AsyncConnection.connect(url, **in_schema(s), row_factory=rows)
    async with connection:
        await connection.execute("SELECT pg_advisory_lock(724501)")
        await connection.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(s.flows.checkpoint_schema))
        )
        await AsyncPostgresSaver(connection).setup()


async def rotate_flows(s: Settings, cipher: Cipher) -> AsyncIterator[tuple[str, int]]:
    """Part of `rotate-key`: the name of every place and how many values were encrypted again there."""
    url, file = s.database.url.get_secret_value(), flow_file(s)
    if s.persistence.checkpoints == "filesystem":
        yield (
            "state of flows",
            await asyncio.to_thread(_files, Path(s.persistence.path) / FLOW_FOLDER, cipher),
        )
        return
    if file and not file.exists():  # no flow has run yet
        return
    engine = make_engine(f"sqlite:///{file}" if file else url, 1)
    try:
        if not file and not await _has_tables(engine, s.flows.checkpoint_schema):
            return
        async for name, done in renewed_tables(
            engine, cipher, bool(file), None if file else s.flows.checkpoint_schema
        ):
            yield f"{name} of flows", done
    finally:
        await engine.dispose()


async def _has_tables(engine: Any, schema: str) -> bool:
    async with engine.connect() as c:
        return await c.scalar(sa.select(sa.func.to_regclass(f"{schema}.checkpoint_blobs"))) is not None


def _files(root: Path, cipher: Cipher) -> int:
    done = 0
    for file in root.rglob("*"):
        if (
            file.is_file()
            and not file.name.startswith(TEMPORARY)
            and (new := renewed(file.read_bytes(), cipher)) is not None
        ):
            write_file(file, new)
            done += 1
    return done
