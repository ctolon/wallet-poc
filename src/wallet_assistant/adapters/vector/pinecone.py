from __future__ import annotations

import asyncio
from typing import Any

from pinecone import AsyncPinecone, NotFoundError, ServerlessSpec

from wallet_assistant.adapters.vector.options import closeness, compare, options, reading, refuse
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": "cosine", "dot": "dotproduct", "l2": "euclidean"}


class PineconeStore:
    """Pinecone serverless, which cannot delete by metadata: a knowledge base is a namespace, a document an id prefix.

    New vectors become visible to searches within seconds.
    """

    def __init__(self, settings: VectorSettings) -> None:
        if not settings.api_key:
            raise RuntimeError("vector.api_key is required for pinecone")
        self._s = settings
        self._index: Any = None  # until the start
        chosen = "Pinecone chooses and tunes the index itself"
        refuse(
            settings,
            index_type=chosen,
            index_params=chosen,
            username="it signs in with vector.api_key",
            password="it signs in with vector.api_key",
            cert_file="its client cannot show a certificate",
            tls_verify="its client always checks the certificate; name its authority in tls.ca_file",
        )
        self._search = options(settings, "search_params", known=("scan_factor", "max_candidates"))
        self._name = settings.collection.replace("_", "-")
        self._cloud, _, self._region = settings.region.partition("/")
        url = settings.url.get_secret_value()
        self._local = "pinecone.io" not in url and url.startswith("http://")
        more: dict[str, Any] = {}
        if settings.timeout:
            more["timeout"] = settings.timeout
        if settings.pool_size:
            more["connection_pool_maxsize"] = settings.pool_size
        # Its client takes ssl_verify and ssl_ca_certs but makes no use of them.
        given = options(settings, "client_options", taken=("ssl_verify", "ssl_ca_certs"))
        with reading("client_options"):
            self._client = AsyncPinecone(
                settings.api_key.get_secret_value(), host=url or None, **(more | given)
            )

    async def start(self, dimensions: int) -> None:
        metric = METRICS[self._s.metric]
        if await self._client.indexes.exists(self._name):
            compare(
                self._s,
                {"metric": metric},
                {"metric": (await self._client.indexes.describe(self._name)).metric},
            )
        else:
            place: dict[str, Any] = {"spec": ServerlessSpec(cloud=self._cloud, region=self._region)}
            place |= options(
                self._s, "collection_params", taken=("name", "dimension", "metric", "vector_type")
            )
            with reading("collection_params"):
                try:
                    await self._client.indexes.create(
                        name=self._name, dimension=dimensions, metric=metric, **place
                    )
                except Exception:
                    if not await self._client.indexes.exists(self._name):  # another process may be faster
                        raise
        async with asyncio.timeout(120):
            while not (index := await self._client.indexes.describe(self._name)).status.ready:  # noqa: ASYNC110
                await asyncio.sleep(1)
        host = index.host or ""
        if self._local:  # the emulator has no TLS
            host = "http://" + host.split("://")[-1]
        self._index = await self._client.index(host=host)
        if self._search:  # a wrong one shows here, not at the first question
            await self.search(["none"], [1.0] * dimensions, 1)

    async def upsert(self, chunks: list[Chunk]) -> None:
        for kb in {c.knowledge_base_id for c in chunks}:
            vectors: list[Any] = [
                (
                    f"{c.document_id}#{c.id}",
                    c.vector,
                    {"doc": c.document_id, "text": c.text, "source": c.source},
                )
                for c in chunks
                if c.knowledge_base_id == kb
            ]
            await self._index.upsert(vectors=vectors, namespace=kb, batch_size=100, show_progress=False)

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        only = {} if documents is None else {"filter": {"doc": {"$in": documents}}}
        replies = await asyncio.gather(
            *(
                self._index.query(
                    vector=vector, top_k=limit, namespace=kb, include_metadata=True, **only, **self._search
                )
                for kb in knowledge_base_ids
            )
        )
        found = [m for reply in replies for m in reply.matches]
        hits = [
            SearchHit(m.metadata["doc"], m.metadata["text"], m.metadata["source"], self._score(m.score))
            for m in found
        ]
        return sorted(hits, key=lambda h: -h.score)[:limit]

    def _score(self, reported: float) -> float:
        return closeness(reported) if self._s.metric == "l2" else reported  # for l2 the squared distance

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        try:
            if not document_id:
                await self._index.delete(delete_all=True, namespace=knowledge_base_id)
                return
            async for page in self._index.list(prefix=f"{document_id}#", namespace=knowledge_base_id):
                if ids := [v.id for v in page.vectors]:
                    await self._index.delete(ids=ids, namespace=knowledge_base_id)
        except NotFoundError:
            pass  # nothing was ever stored there

    async def ping(self) -> None:
        await self._index.describe_index_stats()

    async def close(self) -> None:
        if self._index:
            await self._index.close()
        await self._client.close()
