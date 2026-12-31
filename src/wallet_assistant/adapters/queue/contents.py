"""What Temporal keeps of agents that run inside workflows: encrypted, and large pieces not at all.

Temporal refuses anything above 2 MB and slows down long before that, while one request to a model holds the whole
conversation. Larger pieces go to the database or the file storage, and Temporal gets a reference.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.api.common.v1 import Payload
from temporalio.converter import (
    PayloadCodec,
    StorageDriver,
    StorageDriverClaim,
    StorageDriverRetrieveContext,
    StorageDriverStoreContext,
)

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.tables import run_contents
from wallet_assistant.application.ports import ObjectStorage
from wallet_assistant.domain.models import new_id, now

ENCODING = b"binary/wallet_assistant"


def run_of(workflow_id: str) -> str:
    """`<topic>-<run id>-<round>`: the id of a run has 36 characters."""
    return workflow_id.rpartition("-")[0][-36:]


class SealedPayloads(PayloadCodec):
    def __init__(self, cipher: Cipher) -> None:
        self._cipher = cipher

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [
            Payload(metadata={"encoding": ENCODING}, data=self._cipher.seal(p.SerializeToString()))
            for p in payloads
        ]

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [
            Payload.FromString(self._cipher.unseal(p.data)) if p.metadata.get("encoding") == ENCODING else p
            for p in payloads
        ]


class LargeContents(StorageDriver):
    """The payloads arrive here encrypted. `storage` is None when they stay in the database."""

    def __init__(self, engine: AsyncEngine, storage: ObjectStorage | None) -> None:
        self._engine, self._storage = engine, storage

    def name(self) -> str:
        return "wallet_assistant"

    async def store(
        self, context: StorageDriverStoreContext, payloads: Sequence[Payload]
    ) -> list[StorageDriverClaim]:
        run_id = run_of(str(context.target.id)) if context.target else ""
        claims = []
        for p in payloads:
            id_, data = new_id(), p.SerializeToString()
            row: dict[str, Any] = {"id": id_, "created_at": now(), "run_id": run_id, "data": data}
            if self._storage:
                row["data"] = None
            async with (
                self._engine.begin() as c
            ):  # known before it is there, so that it can always be deleted
                await c.execute(run_contents.insert().values(row))
            if self._storage:
                await self._storage.put(self._key(id_), data, "application/octet-stream")
            claims.append(StorageDriverClaim({"id": id_}))
        return claims

    async def retrieve(
        self, context: StorageDriverRetrieveContext, claims: Sequence[StorageDriverClaim]
    ) -> list[Payload]:
        return [Payload.FromString(await self._read(c.claim_data["id"])) for c in claims]

    async def _read(self, id_: str) -> bytes:
        if self._storage:
            return await self._storage.get(self._key(id_))
        async with self._engine.connect() as c:
            found = await c.execute(sa.select(run_contents.c.data).where(run_contents.c.id == id_))
            return bytes(found.scalar_one())

    @staticmethod
    def _key(id_: str) -> str:
        return f"runs/{id_}"

    async def forget(self, run_id: str) -> None:
        await self._delete(run_contents.c.run_id == run_id)

    async def purge(self, before: datetime) -> None:
        await self._delete(run_contents.c.created_at < before)

    async def _delete(self, which: Any) -> None:
        while True:
            async with self._engine.connect() as c:
                ids = [*(await c.execute(sa.select(run_contents.c.id).where(which).limit(500))).scalars()]
            if not ids:
                return
            if self._storage:
                for id_ in ids:
                    await self._storage.delete(self._key(id_))
            async with self._engine.begin() as c:
                await c.execute(run_contents.delete().where(run_contents.c.id.in_(ids)))
