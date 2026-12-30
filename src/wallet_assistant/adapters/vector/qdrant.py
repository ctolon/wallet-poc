from __future__ import annotations

import math
import uuid
from typing import Any

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from wallet_assistant.adapters.vector.options import (
    closeness,
    compare,
    index_type,
    options,
    reading,
    refuse,
    uses_tls,
)
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": models.Distance.COSINE, "dot": models.Distance.DOT, "l2": models.Distance.EUCLID}
OF_THE_VECTOR = ("datatype", "memory", "on_disk")  # the other collection_params belong to the collection


def _filter(kbs: list[str], documents: list[str] | None = None) -> models.Filter:
    must: list[models.Condition] = [models.FieldCondition(key="kb", match=models.MatchAny(any=kbs))]
    if documents is not None:
        must.append(models.FieldCondition(key="doc", match=models.MatchAny(any=documents)))
    return models.Filter(must=must)


class QdrantStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        refuse(
            settings, username="it signs in with vector.api_key", password="it signs in with vector.api_key"
        )
        uses_tls(settings)
        graph = {"m": 0} if index_type(settings, "hnsw", "hnsw", "flat") == "flat" else {}
        if graph:
            refuse(settings, index_params="index_type flat has nothing to build")
        with reading("index_params"):
            self._graph = (
                models.HnswConfigDiff(**graph, **settings.index_params)
                if graph or settings.index_params
                else None
            )
        search = options(settings, "search_params")
        self._consistency = search.pop("consistency", None)
        with reading("search_params"):
            self._search = models.SearchParams(**search) if search else None
        more: dict[str, Any] = {}
        if settings.pool_size:
            more["pool_size"] = settings.pool_size
        if settings.cert_file:
            more["cert"] = (
                (settings.cert_file, settings.key_file) if settings.key_file else settings.cert_file
            )
        if not settings.tls_verify:
            more["verify"] = False
        more |= options(settings, "client_options", taken=("url", "location", "path", "host"))
        key = settings.api_key.get_secret_value() if settings.api_key else None
        ours = {"api_key": key, "timeout": math.ceil(settings.timeout or 30)}
        with reading("client_options"):
            self._client = AsyncQdrantClient(url=settings.url.get_secret_value(), **(ours | more))

    async def start(self, dimensions: int) -> None:
        given = options(self._s, "collection_params", taken=("vectors", "sparse_vectors", "hnsw_config"))
        with reading("collection_params"):
            vectors = models.VectorParams(
                size=dimensions,
                distance=METRICS[self._s.metric],
                hnsw_config=self._graph,
                **{k: given.pop(k) for k in OF_THE_VECTOR if k in given},
            )
            wanted = models.CreateCollection(vectors=vectors, **given)
        if await self._client.collection_exists(self._name):
            await self._compare(vectors, given)
        else:
            try:
                await self._client.create_collection(
                    self._name, vectors_config=vectors, **{k: getattr(wanted, k) for k in given}
                )
            except UnexpectedResponse as e:
                if e.status_code != 409:  # another process created it first
                    raise
        for field in ("kb", "doc"):
            # Not waited for: on a busy disk it can take longer than the timeout, and searches work without it.
            await self._client.create_payload_index(
                self._name, field, field_schema=models.PayloadSchemaType.KEYWORD, wait=False
            )
        if self._s.search_params:  # a wrong one shows here, not at the first question
            await self.search(["none"], [1.0] * dimensions, 1)

    async def _compare(self, vectors: models.VectorParams, collection: dict[str, Any]) -> None:
        config = (await self._client.get_collection(self._name)).config.model_dump(
            mode="json", exclude_none=True
        )
        params: dict[str, Any] = config.pop("params")
        has: dict[str, Any] = params.pop("vectors", {})
        config["hnsw_config"] = config.get("hnsw_config", {}) | has.pop("hnsw_config", {})
        asked = vectors.model_dump(mode="json", exclude_none=True)
        asked["metric"], has["metric"] = asked.pop("distance"), has.pop("distance", None)
        compare(self._s, collection | asked, params | config | has)

    async def upsert(self, chunks: list[Chunk]) -> None:
        points = [
            models.PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_OID, c.id)),
                vector=c.vector,
                payload={"kb": c.knowledge_base_id, "doc": c.document_id, "text": c.text, "source": c.source},
            )
            for c in chunks
        ]
        await self._client.upsert(self._name, points=points, wait=True)

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        reply = await self._client.query_points(
            self._name,
            query=vector,
            query_filter=_filter(knowledge_base_ids, documents),
            limit=limit,
            with_payload=True,
            search_params=self._search,
            consistency=self._consistency,
        )
        return [
            SearchHit(p.payload["doc"], p.payload["text"], p.payload["source"], self._score(p.score))
            for p in reply.points
            if p.payload
        ]

    def _score(self, reported: float) -> float:
        return closeness(reported**2) if self._s.metric == "l2" else reported

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        await self._client.delete(
            self._name,
            points_selector=models.FilterSelector(
                filter=_filter([knowledge_base_id], [document_id] if document_id else None)
            ),
            wait=True,
        )

    async def ping(self) -> None:
        await self._client.get_collections()

    async def close(self) -> None:
        await self._client.close()
