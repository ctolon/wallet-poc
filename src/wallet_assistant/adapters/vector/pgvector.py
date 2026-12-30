from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC, Vector
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from wallet_assistant.adapters.vector.options import closeness, compare, index_type, options, reading, refuse
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

log = logging.getLogger(__name__)

TYPES: dict[str, Any] = {"vector": Vector, "halfvec": HALFVEC}
LONGEST = {("hnsw", "vector"): 2000, ("hnsw", "halfvec"): 4000, ("ivfflat", "vector"): 2000, ("ivfflat", "halfvec"): 4000, ("diskann", "vector"): 16000}  # fmt: skip
OPERATORS = {"cosine": "cosine", "dot": "ip", "l2": "l2"}
# Without these an index can return too few rows when the filter removes most of them.
SCAN = {"hnsw": {"iterative_scan": "strict_order"}, "ivfflat": {"iterative_scan": "relaxed_order"}}
FOUND = """
SELECT m.amname AS method, o.opcname AS operators, c.reloptions AS params, t.typname AS type
FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_index i ON i.indrelid = a.attrelid AND i.indkey[0] = a.attnum
LEFT JOIN pg_class c ON c.oid = i.indexrelid LEFT JOIN pg_am m ON m.oid = c.relam LEFT JOIN pg_opclass o ON o.oid = i.indclass[0]
WHERE a.attrelid = to_regclass(quote_ident(:name)) AND a.attname = 'vector'
"""


class PgVectorStore:
    """Uses `vector.url`, which may be the application database or a separate one."""

    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        login, tls = (
            "it is part of vector.url",
            "vector.url has it: ?sslmode=verify-full&sslrootcert=...&sslcert=...&sslkey=...",
        )
        refuse(settings, api_key=login, username=login, password=login, cert_file=tls, tls_verify=tls)
        self._index = index_type(settings, "hnsw", "hnsw", "ivfflat", "diskann", "flat")
        if self._index == "flat":
            refuse(
                settings,
                index_params="there is no index to build",
                search_params="there is no index to search",
            )
        self._storage = options(settings, "collection_params")
        self._type = self._storage.pop("type", "vector")
        if self._type not in TYPES:
            raise ValueError(f"vector.collection_params: type is vector or halfvec, not {self._type}")
        if self._index != "flat" and (self._index, self._type) not in LONGEST:
            raise ValueError(f"a {self._index} index does not work with {self._type}")
        # Names without a dot belong to the index: ef_search is hnsw.ef_search.
        known = (
            ("query_search_list_size", "query_rescore") if self._index == "diskann" else None
        )  # its extension takes any name
        search = SCAN.get(self._index, {}) | options(settings, "search_params", known=known)
        self._local = {k if "." in k else f"{self._index}.{k}": str(v) for k, v in search.items()}
        size = settings.pool_size or 5
        more = {"pool_size": size, "max_overflow": size, "pool_pre_ping": True} | options(
            settings, "client_options"
        )
        more["connect_args"] = {"connect_timeout": 10} | more.get("connect_args", {})
        address = settings.url.get_secret_value().replace("postgresql://", "postgresql+psycopg://", 1)
        with reading("client_options"):
            self._engine: AsyncEngine = create_async_engine(address, **more)

    async def start(self, dimensions: int) -> None:
        self._t = sa.Table(
            self._name, sa.MetaData(), sa.Column("id", sa.Text, primary_key=True), sa.Column("kb", sa.Text, nullable=False),
            sa.Column("doc", sa.Text, nullable=False), sa.Column("text", sa.Text, nullable=False), sa.Column("source", sa.Text, nullable=False),
            sa.Column("vector", TYPES[self._type](dimensions), nullable=False), sa.Index(f"ix_{self._name}_kb_doc", "kb", "doc"),
            postgresql_with=self._storage,
        )  # fmt: skip
        operators = f"{self._type}_{OPERATORS[self._s.metric]}_ops"
        if self._fits(dimensions):
            sa.Index(
                f"ix_{self._name}_{self._index}",
                self._t.c.vector,
                postgresql_using=self._index,
                postgresql_with=self._s.index_params,
                postgresql_ops={"vector": operators},
            )
        async with self._engine.begin() as c:
            await c.execute(
                sa.text("SELECT pg_advisory_xact_lock(724501)")
            )  # several processes start at once
            await c.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            if self._index == "diskann":
                await c.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vectorscale"))
            before = (await c.execute(sa.text(FOUND), {"name": self._name})).all()
            await c.run_sync(self._t.metadata.create_all)
            if before:
                wanted = {
                    "index_type": self._index if self._fits(dimensions) else "flat",
                    "operators": operators,
                    "type": self._type,
                }
                compare(self._s, wanted | self._s.index_params, _described(before, wanted["index_type"]))
            # The server knows the names of these settings only after it has loaded the extension.
            await c.execute(sa.text("SELECT '[1]'::vector"))
            await self._tune(c)

    def _fits(self, dimensions: int) -> bool:
        longest = LONGEST.get((self._index, self._type), 0)
        if self._index == "flat" or dimensions <= longest:
            return self._index != "flat"
        way = "Set vector.collection_params to {type: halfvec} (up to 4000), or let the model return shorter vectors"
        if self._s.index_type:
            raise ValueError(
                f"a {self._index} index on {self._type} holds {longest} dimensions, not {dimensions}. {way}, or take index_type flat"
            )
        log.warning(
            "%s dimensions are too many for an index, so every search reads all passages of its knowledge bases. %s",
            dimensions,
            way,
        )
        return False

    async def _tune(self, c: AsyncConnection) -> None:
        for name, value in self._local.items():
            await c.execute(sa.select(sa.func.set_config(name, value, True)))

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[AsyncConnection]:
        async with self._engine.begin() as c:
            if self._s.timeout:
                await c.execute(
                    sa.select(sa.func.set_config("statement_timeout", str(int(self._s.timeout * 1000)), True))
                )
            yield c

    async def upsert(self, chunks: list[Chunk]) -> None:
        rows = [
            {
                "id": c.id,
                "kb": c.knowledge_base_id,
                "doc": c.document_id,
                "text": c.text,
                "source": c.source,
                "vector": c.vector,
            }
            for c in chunks
        ]
        query = insert(self._t).values(rows)
        async with self._transaction() as c:
            await c.execute(
                query.on_conflict_do_update(
                    index_elements=["id"], set_={k: query.excluded[k] for k in ("text", "source", "vector")}
                )
            )

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        column = self._t.c.vector
        between = {
            "cosine": column.cosine_distance,
            "dot": column.max_inner_product,
            "l2": column.l2_distance,
        }
        distance = between[self._s.metric](vector).label("distance")
        query = (
            sa.select(self._t.c.doc, self._t.c.text, self._t.c.source, distance)
            .where(
                self._t.c.kb.in_(knowledge_base_ids),
                *([] if documents is None else [self._t.c.doc.in_(documents)]),
            )
            .order_by(distance)
            .limit(limit)
        )
        async with self._transaction() as c:
            await self._tune(c)
            rows = sorted(
                await c.execute(query), key=lambda r: r.distance
            )  # relaxed_order is only nearly sorted
        return [SearchHit(r.doc, r.text, r.source, self._score(r.distance)) for r in rows]

    def _score(self, distance: float) -> float:
        if self._s.metric == "l2":
            return closeness(distance**2)
        return -distance if self._s.metric == "dot" else 1 - distance

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        query = self._t.delete().where(self._t.c.kb == knowledge_base_id)
        async with self._transaction() as c:
            await c.execute(query.where(self._t.c.doc == document_id) if document_id else query)

    async def ping(self) -> None:
        async with self._transaction() as c:
            await c.execute(sa.text("SELECT 1"))

    async def close(self) -> None:
        await self._engine.dispose()


def _described(rows: Any, wanted: str) -> dict[str, Any]:
    """The index of the table. While one replaces another there are two; the wanted one counts."""
    row = next((r for r in rows if r.method == wanted), rows[0])
    if not row.method:
        return {"index_type": "flat", "type": row.type}
    built = dict(p.split("=", 1) for p in row.params or [])
    return {"index_type": row.method, "operators": row.operators, "type": row.type} | built
