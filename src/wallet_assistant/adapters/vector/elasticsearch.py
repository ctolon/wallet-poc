from __future__ import annotations

from typing import Any

from elasticsearch import AsyncElasticsearch, BadRequestError
from elasticsearch.helpers import async_bulk

from wallet_assistant.adapters.vector.options import compare, from_lucene, options, reading, trusted, uses_tls
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": "cosine", "dot": "max_inner_product", "l2": "l2_norm"}
SET_HERE = ("field", "query_vector", "query_vector_builder", "k", "filter")


def terms(knowledge_base_ids: list[str], documents: list[str] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"terms": {"kb": knowledge_base_ids}}]
    return out if documents is None else [*out, {"terms": {"doc": documents}}]


class ElasticsearchStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        uses_tls(settings)
        self._search = options(settings, "search_params", taken=SET_HERE)
        auth: dict[str, Any] = {}
        if settings.api_key:
            auth = {"api_key": settings.api_key.get_secret_value()}
        elif settings.username and settings.password:
            auth = {"basic_auth": (settings.username, settings.password.get_secret_value())}
        more: dict[str, Any] = {"request_timeout": settings.timeout or 30}
        if settings.pool_size:
            more["connections_per_node"] = settings.pool_size
        if settings.cert_file:
            more |= {"client_cert": settings.cert_file, "client_key": settings.key_file or settings.cert_file}
        if not settings.tls_verify:
            more["verify_certs"] = False
        elif trusted() and settings.url.get_secret_value().startswith("https"):
            more["ca_certs"] = trusted()
        with reading("client_options"):
            self._client = AsyncElasticsearch(
                settings.url.get_secret_value(), **(auth | more | options(settings, "client_options"))
            )

    async def start(self, dimensions: int) -> None:
        if await self._client.indices.exists(index=self._name):
            await self._compare()
        else:
            await self._create(dimensions)
        if self._s.search_params:  # a wrong one shows here, not at the first question
            await self.search(["none"], [1.0] * dimensions, 1)

    def _index_options(self) -> dict[str, Any]:
        """Empty without settings: Elasticsearch then chooses by the number of dimensions."""
        kind = {"type": self._s.index_type.lower()} if self._s.index_type else {}
        if self._s.index_params and not kind:
            raise ValueError("vector.index_params needs vector.index_type with elasticsearch")
        return kind | options(self._s, "index_params", taken=("type",))

    async def _create(self, dimensions: int) -> None:
        keyword = {"type": "keyword"}
        vector = {
            "type": "dense_vector",
            "dims": dimensions,
            "index": True,
            "similarity": METRICS[self._s.metric],
        }
        if self._index_options():
            vector["index_options"] = self._index_options()
        properties = {
            "kb": keyword, "doc": keyword, "source": keyword, "text": {"type": "text"},
            "vector": vector,
        }  # fmt: skip
        try:
            await self._client.indices.create(
                index=self._name,
                mappings={"properties": properties},
                settings=self._s.collection_params or None,
            )
        except BadRequestError as e:
            if "resource_already_exists" not in str(e):
                raise

    async def _compare(self) -> None:
        reply = await self._client.indices.get(index=self._name)  # the name may be an alias
        index = next(iter(reply.values()))
        vector: dict[str, Any] = index["mappings"]["properties"]["vector"]
        wanted = {
            "metric": METRICS[self._s.metric],
            "index_options": self._index_options(),
            "index": self._s.collection_params,
        }
        found = {
            "metric": vector.get("similarity", "cosine"),
            "index_options": vector.get("index_options", {}),
            "index": index["settings"]["index"],
        }
        compare(self._s, wanted, found)

    async def upsert(self, chunks: list[Chunk]) -> None:
        actions = [
            {
                "_index": self._name,
                "_id": c.id,
                "_source": {
                    "kb": c.knowledge_base_id,
                    "doc": c.document_id,
                    "text": c.text,
                    "source": c.source,
                    "vector": c.vector,
                },
            }
            for c in chunks
        ]
        await async_bulk(self._client, actions, refresh="wait_for")

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        knn = {
            "field": "vector",
            "query_vector": vector,
            "k": limit,
            "num_candidates": max(limit * 10, 100),
            "filter": terms(knowledge_base_ids, documents),
        } | self._search
        knn["num_candidates"] = max(knn["num_candidates"], limit)
        reply = await self._client.search(
            index=self._name, knn=knn, size=limit, source_includes=["doc", "text", "source"]
        )
        return [
            SearchHit(
                h["_source"]["doc"],
                h["_source"]["text"],
                h["_source"]["source"],
                from_lucene(self._s.metric, h["_score"]),
            )
            for h in reply["hits"]["hits"]
        ]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        await self._client.delete_by_query(
            index=self._name,
            query={"bool": {"filter": terms([knowledge_base_id], [document_id] if document_id else None)}},
            refresh=True,
            conflicts="proceed",
        )

    async def ping(self) -> None:
        await self._client.cluster.health(timeout="3s")

    async def close(self) -> None:
        await self._client.close()
