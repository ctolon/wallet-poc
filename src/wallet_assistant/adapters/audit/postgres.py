from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from wallet_assistant.config.settings import AuditCopySettings

FIELDS = ("chain", "seq", "id", "created_at", "actor", "action", "resource", "detail", "prev_hash", "hash")


class PostgresAudit:
    """A table in another database. The user of this address needs INSERT and nothing else."""

    def __init__(self, settings: AuditCopySettings) -> None:
        if not settings.url:
            raise RuntimeError("audit.copy_to.url is missing")
        self._url = settings.url.get_secret_value().replace("postgresql+psycopg://", "postgresql://", 1)
        self._insert = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
            sql.Identifier(*settings.table.split(".")),
            sql.SQL(", ").join(map(sql.Identifier, FIELDS)),
            sql.SQL(", ").join(sql.Placeholder() * len(FIELDS)),
        )

    async def write(self, entries: list[dict[str, Any]]) -> None:
        rows = [[Jsonb(x[f]) if f == "detail" else x[f] for f in FIELDS] for x in entries]
        async with (
            await psycopg.AsyncConnection.connect(self._url, connect_timeout=10) as c,
            c.cursor() as cursor,
        ):
            await cursor.executemany(self._insert, rows)

    async def close(self) -> None: ...
