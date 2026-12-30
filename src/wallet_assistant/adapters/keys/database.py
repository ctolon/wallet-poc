from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from wallet_assistant.adapters.persistence.dialect import is_sqlite
from wallet_assistant.adapters.persistence.tables import encryption_keys as t
from wallet_assistant.application.ports import StoredKey
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.models import now


class DatabaseKeys:
    """The table `encryption_keys` of the application's database. A connection is only open while it is needed."""

    def __init__(self, s: Settings) -> None:
        url, lite = s.database.url.get_secret_value(), is_sqlite(s.database.url.get_secret_value())
        limit = {"timeout": 30} if lite else {"connect_timeout": s.database.connect_timeout}
        self._engine = sa.create_engine(
            url if lite else url.replace("postgresql://", "postgresql+psycopg://", 1),
            poolclass=sa.NullPool,
            connect_args=limit,
        )

    def all(self) -> list[StoredKey]:
        with self._engine.connect() as c:
            rows = c.execute(sa.select(t).order_by(t.c.number)).mappings().all()
        return [
            StoredKey(r["id"], r["number"], r["wrapped"], r["wrapped_by"], r["active_from"]) for r in rows
        ]

    def add(self, key: StoredKey) -> bool:
        row = {
            "id": key.name,
            "created_at": now(),
            "number": key.number,
            "wrapped": key.wrapped,
            "wrapped_by": key.wrapped_by,
            "active_from": key.active_from,
        }
        try:
            with self._engine.begin() as c:
                c.execute(t.insert().values(row))
        except IntegrityError:
            return False
        return True

    def replace(self, key: StoredKey, wrapped: str, wrapped_by: str) -> bool:
        with self._engine.begin() as c:
            change = (
                sa.update(t)
                .where(t.c.id == key.name, t.c.wrapped == key.wrapped)
                .values(wrapped=wrapped, wrapped_by=wrapped_by)
            )
            return c.execute(change).rowcount == 1

    def close(self) -> None:
        self._engine.dispose()
