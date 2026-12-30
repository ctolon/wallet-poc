"""Files that agents keep, per conversation or per user. Content is encrypted; paths are not."""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.dialect import insert
from wallet_assistant.adapters.persistence.tables import agent_files as table
from wallet_assistant.domain.models import new_id, now


class AgentFiles:
    """`owner` says whose files they are: `thread/<id>`, `plan/<id>` or the result of `of_user`."""

    def __init__(self, engine: AsyncEngine, cipher: Cipher) -> None:
        self._engine, self._cipher = engine, cipher

    @staticmethod
    def of_user(user_id: str) -> str:
        return f"user/{hashlib.sha256(user_id.encode()).hexdigest()}"

    async def paths(self, owner: str) -> dict[str, int]:
        """Size of every file by path."""
        query = sa.select(table.c.path, table.c.size).where(table.c.owner == owner).order_by(table.c.path)
        async with self._engine.connect() as c:
            return {row.path: row.size for row in await c.execute(query)}

    async def read(self, owner: str, path: str) -> bytes | None:
        query = sa.select(table.c.content).where(table.c.owner == owner, table.c.path == path)
        async with self._engine.connect() as c:
            found = (await c.execute(query)).scalar()
        return base64.b64decode(self._cipher.decrypt(found)) if found is not None else None

    async def write(self, owner: str, path: str, data: bytes) -> None:
        content = self._cipher.encrypt(base64.b64encode(data).decode())
        values = {
            "id": new_id(),
            "created_at": now(),
            "owner": owner,
            "path": path,
            "size": len(data),
            "content": content,
        }
        changed = {k: values[k] for k in ("created_at", "size", "content")}
        query = (
            insert(self._engine, table)
            .values(values)
            .on_conflict_do_update(index_elements=["owner", "path"], set_=changed)
        )
        async with self._engine.begin() as c:
            await c.execute(query)

    async def delete(self, owner: str, path: str | None = None) -> int:
        """Remove one file or folder, or everything."""
        query = sa.delete(table).where(table.c.owner == owner)
        if path is not None:
            query = query.where(
                sa.or_(table.c.path == path, table.c.path.startswith(f"{path}/", autoescape=True))
            )
        async with self._engine.begin() as c:
            return (await c.execute(query)).rowcount

    async def purge(self, before: datetime) -> int:
        """Files of users that nobody has changed since."""
        async with self._engine.begin() as c:
            return (
                await c.execute(
                    sa.delete(table).where(table.c.owner.startswith("user/"), table.c.created_at < before)
                )
            ).rowcount
