"""How LangGraph stores what it saves: encrypted with the key of the application, and nothing left out."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import sqlalchemy as sa
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.persistence.crypto import Cipher

BATCH = 200


class _ForLangGraph:
    """The type that LangGraph stores with a value then ends with the name of the key."""

    def __init__(self, cipher: Cipher) -> None:
        self._cipher = cipher

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        return self._cipher.lock(plaintext)

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        return self._cipher.unlock(ciphername, ciphertext)


class _Hidden:
    """A text or a number on its way to the encrypted values."""

    def __init__(self, value: Any) -> None:
        self.value = value


class _Serializer(EncryptedSerializer):
    def dumps_typed(self, obj: Any) -> tuple[str, bytes]:
        return super().dumps_typed(obj.value if isinstance(obj, _Hidden) else obj)


def serializer(cipher: Cipher) -> EncryptedSerializer | None:
    return _Serializer(_ForLangGraph(cipher)) if cipher.name else None


def renew(kind: str, data: bytes, cipher: Cipher) -> tuple[str, bytes]:
    """The same value and type with the current key."""
    plain, _, name = kind.partition("+")
    name, sealed = cipher.lock(cipher.unlock(name, data) if name else data)
    return f"{plain}+{name}", sealed


async def renewed_tables(
    engine: AsyncEngine, cipher: Cipher, lite: bool, schema: str | None = None
) -> AsyncIterator[tuple[str, int]]:
    """Encrypts the tables of LangGraph again: the type of a value names its key."""
    step = ["thread_id", "checkpoint_ns", "checkpoint_id"]
    places = (
        [("checkpoints", step, "checkpoint"), ("writes", [*step, "task_id", "idx"], "value")]
        if lite
        else [
            ("checkpoint_blobs", [*step[:2], "channel", "version"], "blob"),
            ("checkpoint_writes", [*step, "task_id", "idx"], "blob"),
        ]
    )
    for name, key, content in places:
        table = sa.table(
            name,
            *(sa.column(k) for k in key),
            sa.column("type", sa.Text),
            sa.column(content, sa.LargeBinary),
            schema=schema,
        )
        kind, value, done = table.c.type, table.c[content], 0
        query = (
            sa.select(table)
            .where(kind.not_like(f"%+{cipher.name}"), kind != "empty", value.is_not(None))
            .limit(BATCH)
        )
        while True:
            async with engine.connect() as c:
                rows = list((await c.execute(query)).mappings())
            if not rows:
                break
            async with engine.begin() as c:
                for r in rows:
                    new_kind, new = renew(r["type"], bytes(r[content]), cipher)
                    change = (
                        sa.update(table)
                        .where(*(table.c[k] == r[k] for k in key), kind == r["type"])
                        .values({"type": new_kind, content: new})
                    )
                    done += (await c.execute(change)).rowcount
        yield name, done


def postgres_saver(connection: Any, serde: EncryptedSerializer | None) -> Any:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    class Saver(AsyncPostgresSaver):
        """LangGraph writes texts and numbers of a state as they are, beside the encrypted values. Here they go among those."""

        async def aput(
            self,
            config: RunnableConfig,
            checkpoint: Checkpoint,
            metadata: CheckpointMetadata,
            new_versions: ChannelVersions,
        ) -> RunnableConfig:
            values = checkpoint["channel_values"]
            hidden = (
                {
                    k: _Hidden(v)
                    for k, v in values.items()
                    if isinstance(v, str | int | float) and not isinstance(v, bool)
                }
                if serde
                else {}
            )
            versions = {
                k: checkpoint["channel_versions"][k] for k in hidden if k in checkpoint["channel_versions"]
            }
            sealed: Any = {**checkpoint, "channel_values": {**values, **{k: hidden[k] for k in versions}}}
            return await super().aput(config, sealed, metadata, {**new_versions, **versions})

    return Saver(connection, serde=serde)
