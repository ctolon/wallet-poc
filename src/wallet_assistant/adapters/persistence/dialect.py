"""What differs between PostgreSQL and SQLite. SQLite is for one machine: development, tests, a small tool of your own."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import import_module
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from wallet_assistant.adapters.extras import needs


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite:")


def make_engine(url: str, pool_size: int, connect_timeout: int = 10) -> AsyncEngine:
    if not is_sqlite(url):
        return create_async_engine(
            url.replace("postgresql://", "postgresql+psycopg://", 1),
            pool_size=pool_size,
            max_overflow=pool_size,
            pool_pre_ping=True,
            connect_args={"connect_timeout": connect_timeout},
        )
    with needs("a sqlite: database", "sqlite"):
        import_module("aiosqlite")
    engine = create_async_engine(url.replace("sqlite:", "sqlite+aiosqlite:", 1), connect_args={"timeout": 30})

    @event.listens_for(engine.sync_engine, "connect")
    def _prepare(connection: Any, _: Any) -> None:
        connection.isolation_level = None  # the driver would start transactions too late
        cursor = connection.cursor()
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON"):
            cursor.execute(f"PRAGMA {pragma}")
        cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(connection: sa.Connection) -> None:
        # One transaction at a time. Otherwise one that reads first and writes later fails when another was faster.
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def beside(url: str) -> str:
    """Where the agents keep their steps. In SQLite a file of its own, so that a step can be saved during a transaction."""
    return f"{url}.checkpoints" if is_sqlite(url) else url


def insert(engine: AsyncEngine, table: sa.Table) -> Any:
    """An INSERT that can say what to do about conflicts."""
    return (sqlite if engine.dialect.name == "sqlite" else postgresql).insert(table)


class Moment(sa.TypeDecorator[datetime]):
    """A point in time. SQLite has no time zones, so there it is stored in UTC."""

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.astimezone(UTC).replace(tzinfo=None) if value and dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value and dialect.name == "sqlite" else value


Json = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")
Texts = postgresql.ARRAY(sa.Text).with_variant(sa.JSON(), "sqlite")
