from __future__ import annotations

import inspect
from typing import Any

from opensearchpy import AIOHttpConnection, AsyncOpenSearch, AsyncTransport
from opensearchpy.exceptions import RequestError
from opensearchpy.helpers import async_bulk

from wallet_assistant.adapters.vector.options import (
    compare,
    from_lucene,
    index_type,
    options,
    refuse,
    uses_tls,
)
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": "cosinesimil", "dot": "innerproduct", "l2": "l2"}
OF_THE_FIELD = ("compression_level", "mode", "model_id")  # the other index_params belong to the method
OF_THE_QUERY = ("rescore", "expand_nested_docs", "boost")  # the other search_params are method_parameters


def _names(*of: Any) -> set[str]:
    return {n for x in of for n in inspect.signature(x).parameters} - {
        "self",
        "kwargs",
        "hosts",
        "host",
        "loop",
    }


def terms(knowledge_base_ids: list[str], documents: list[str] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"terms": {"kb": knowledge_base_ids}}]
    return out if documents is None else [*out, {"terms": {"doc": documents}}]


class OpenSearchStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        refuse(settings, api_key="it signs in with vector.username and vector.password")
        uses_tls(settings)
        self._field = self._vector()
        search = options(settings, "search_params")
        self._search = {k: search.pop(k) for k in OF_THE_QUERY if k in search}
        if search:
            self._search["method_parameters"] = search
        auth: dict[str, Any] = {}
        if settings.username and settings.password:
            auth = {"http_auth": (settings.username, settings.password.get_secret_value())}
        more: dict[str, Any] = {"timeout": settings.timeout or 30}
        if settings.pool_size:
            more["maxsize"] = settings.pool_size
        if settings.cert_file:
            more |= {"client_cert": settings.cert_file, "client_key": settings.key_file or settings.cert_file}
        if not settings.tls_verify:
            more["verify_certs"] = False
        more |= options(settings, "client_options", known=_names(AsyncTransport, AIOHttpConnection))
        self._client = AsyncOpenSearch(hosts=[settings.url.get_secret_value()], **(auth | more))

    def _vector(self) -> dict[str, Any]:
        s, given = self._s, options(self._s, "index_params", taken=("name", "space_type"))
        kind = index_type(s, "hnsw", "hnsw", "flat", "ivf", "disk_ann")
        field = {k: given.pop(k) for k in OF_THE_FIELD if k in given}
        if "model_id" in field:  # the trained model holds the method and the metric
            return field
        if kind == "ivf":
            raise ValueError(
                "an ivf index of opensearch needs a trained model: set vector.index_params to {model_id: ...}"
            )
        method = {"name": kind, "space_type": METRICS[s.metric]}
        if kind != "flat":  # it has only one
            method["engine"] = given.pop(
                "engine", "jvector" if kind == "disk_ann" else "faiss" if field else "lucene"
            )
        return field | {"method": method | ({"parameters": given} if given else {})}

    async def start(self, dimensions: int) -> None:
        if await self._client.indices.exists(index=self._name):
            await self._compare()
        else:
            await self._create(dimensions)
        if self._s.search_params:  # a wrong one shows here, not at the first question
            await self.search(["none"], [1.0] * dimensions, 1)

    async def _create(self, dimensions: int) -> None:
        keyword = {"type": "keyword"}
        size = {} if "model_id" in self._field else {"dimension": dimensions}
        properties = {
            "kb": keyword, "doc": keyword, "source": keyword, "text": {"type": "text"},
            "vector": {"type": "knn_vector"} | size | self._field,
        }  # fmt: skip
        try:
            await self._client.indices.create(
                index=self._name,
                body={
                    "settings": {"index.knn": True} | self._s.collection_params,
                    "mappings": {"properties": properties},
                },
            )
        except RequestError as e:
            if "resource_already_exists" not in str(e):
                raise

    async def _compare(self) -> None:
        reply = await self._client.indices.get(index=self._name)  # the name may be an alias
        index = next(iter(reply.values()))
        vector: dict[str, Any] = index["mappings"]["properties"]["vector"]
        wanted, found = (
            self._field | {"index": self._s.collection_params},
            vector | {"index": index["settings"]["index"]},
        )
        for x in (wanted, found):
            if "method" in x:
                x["metric"] = x["method"].get("space_type")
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
            "vector": {
                "vector": vector,
                "k": limit,
                "filter": {"bool": {"filter": terms(knowledge_base_ids, documents)}},
            }
            | self._search
        }
        body = {"size": limit, "query": {"knn": knn}, "_source": ["doc", "text", "source"]}
        reply = await self._client.search(index=self._name, body=body)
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
        body = {
            "query": {"bool": {"filter": terms([knowledge_base_id], [document_id] if document_id else None)}}
        }
        await self._client.delete_by_query(
            index=self._name, body=body, params={"refresh": "true", "conflicts": "proceed"}
        )

    async def ping(self) -> None:
        await self._client.cluster.health()

    async def close(self) -> None:
        await self._client.close()
