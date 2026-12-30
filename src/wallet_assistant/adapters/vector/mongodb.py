from __future__ import annotations

import asyncio
import contextlib
import math
from typing import Any

from pymongo import AsyncMongoClient, ReplaceOne
from pymongo.errors import CollectionInvalid, ConfigurationError
from pymongo.operations import SearchIndexModel

from wallet_assistant.adapters.vector.options import compare, index_type, options, reading, refuse
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

INDEX = "vectors"
METRICS = {"cosine": "cosine", "dot": "dotProduct", "l2": "euclidean"}
SEARCH = ("exact", "numCandidates", "searchNodePreference")


class MongoVectorStore:
    """MongoDB Vector Search (Atlas, or a self-managed server with mongot). The index follows writes within seconds."""

    def __init__(self, settings: VectorSettings) -> None:
        self._s = settings
        refuse(
            settings,
            api_key="it signs in with vector.username and vector.password, or with vector.url",
            key_file="its client wants the key in the same file as the certificate",
        )
        self._kind = index_type(settings, "hnsw", "hnsw", "flat")
        self._build = options(
            settings, "index_params", taken=("type", "path", "numDimensions", "similarity", "indexingMethod")
        )
        if settings.index_type:
            self._build["indexingMethod"] = self._kind
        self._definition = options(settings, "collection_params", taken=("fields",))
        self._search = options(
            settings, "search_params", known=SEARCH
        )  # the server says nothing about others
        more: dict[str, Any] = {"serverSelectionTimeoutMS": 10_000}
        if settings.username and settings.password:
            more |= {"username": settings.username, "password": settings.password.get_secret_value()}
        if settings.timeout:
            more["timeoutMS"] = math.ceil(settings.timeout * 1000)
        if settings.pool_size:
            more["maxPoolSize"] = settings.pool_size
        if settings.cert_file:
            more["tlsCertificateKeyFile"] = settings.cert_file
        if not settings.tls_verify:
            more["tlsAllowInvalidCertificates"] = True
        with reading("client_options", ConfigurationError):
            self._client: Any = AsyncMongoClient(
                settings.url.get_secret_value(), **(more | options(settings, "client_options"))
            )
        self._chunks = self._client.get_default_database("wallet_assistant")[settings.collection]

    async def start(self, dimensions: int) -> None:
        if self._chunks.name not in await self._chunks.database.list_collection_names():
            with contextlib.suppress(
                CollectionInvalid
            ):  # an index needs an existing collection; another process may be faster
                await self._chunks.database.create_collection(self._chunks.name)
        await self._chunks.create_index([("kb", 1), ("doc", 1)])
        vector = {
            "type": "vector",
            "path": "vector",
            "numDimensions": dimensions,
            "similarity": METRICS[self._s.metric],
        } | self._build
        if indexes := await self._indexes():
            found: dict[str, Any] = indexes[0]["latestDefinition"]
            has = next(f for f in found["fields"] if f["type"] == "vector")
            compare(
                self._s,
                vector | self._definition | {"metric": vector["similarity"]},
                found
                | {"quantization": "none", "indexingMethod": "hnsw"}
                | has
                | {"metric": has["similarity"]},
            )
        else:
            definition = {
                "fields": [vector, {"type": "filter", "path": "kb"}, {"type": "filter", "path": "doc"}]
            } | self._definition
            model = SearchIndexModel(definition=definition, name=INDEX, type="vectorSearch")
            await self._chunks.create_search_index(model)
        async with asyncio.timeout(60):
            while not any(i.get("queryable") for i in await self._indexes()):  # noqa: ASYNC110
                await asyncio.sleep(0.3)
        if self._s.search_params:  # a wrong one shows here, not at the first question
            await self.search(["none"], [1.0] * dimensions, 1)

    async def _indexes(self) -> list[dict[str, Any]]:
        return await (await self._chunks.list_search_indexes(INDEX)).to_list()

    async def upsert(self, chunks: list[Chunk]) -> None:
        rows = [
            {"_id": c.id, "kb": c.knowledge_base_id, "doc": c.document_id, "text": c.text, "source": c.source, "vector": c.vector}
            for c in chunks
        ]  # fmt: skip
        await self._chunks.bulk_write(
            [ReplaceOne({"_id": r["_id"]}, r, upsert=True) for r in rows], ordered=False
        )

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        nearest = {
            "index": INDEX, "path": "vector", "queryVector": vector, "limit": limit,
            "filter": {"kb": {"$in": knowledge_base_ids}} | ({} if documents is None else {"doc": {"$in": documents}}),
        }  # fmt: skip
        nearest |= self._search
        if not nearest.get("exact"):  # an exact search has no candidates
            nearest["numCandidates"] = max(nearest.get("numCandidates", max(limit * 20, 100)), limit)
        shown = {"doc": 1, "text": 1, "source": 1, "score": {"$meta": "vectorSearchScore"}}
        rows = await self._chunks.aggregate([{"$vectorSearch": nearest}, {"$project": shown}])
        # The cosine and the dot product are reported as (1 + x) / 2.
        return [
            SearchHit(
                r["doc"], r["text"], r["source"], r["score"] if self._s.metric == "l2" else 2 * r["score"] - 1
            )
            async for r in rows
        ]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        where = {"kb": knowledge_base_id} | ({"doc": document_id} if document_id else {})
        await self._chunks.delete_many(where)

    async def ping(self) -> None:
        await self._client.admin.command("ping")

    async def close(self) -> None:
        await self._client.close()
