from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager
from typing import Any
from urllib.parse import urlsplit

import chromadb
from chromadb.api.collection_configuration import (
    CreateHNSWConfiguration,
    CreateSpannConfiguration,
    UpdateHNSWConfiguration,
    UpdateSpannConfiguration,
)
from chromadb.config import Settings as ClientSettings

from wallet_assistant.adapters.vector.options import (
    closeness,
    compare,
    different,
    index_type,
    options,
    reading,
    refuse,
    trusted,
    uses_tls,
)
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": "cosine", "dot": "ip", "l2": "l2"}
BUILD: dict[str, Any] = {"hnsw": CreateHNSWConfiguration, "spann": CreateSpannConfiguration}
CHANGE: dict[str, Any] = {"hnsw": UpdateHNSWConfiguration, "spann": UpdateSpannConfiguration}


class ChromaStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        refuse(
            settings,
            username="set chroma_client_auth_provider and chroma_client_auth_credentials in vector.client_options",
            password="set chroma_client_auth_provider and chroma_client_auth_credentials in vector.client_options",
            cert_file="its client cannot show a certificate",
            collection_params="it has none; tenant and database are in vector.client_options",
        )
        uses_tls(settings)
        self._url = urlsplit(settings.url.get_secret_value())
        self._kind = index_type(settings, "hnsw", "hnsw", "spann")
        self._build = options(
            settings, "index_params", known=set(BUILD[self._kind].__annotations__) - {"space"}
        )
        self._change = options(settings, "search_params", known=CHANGE[self._kind].__annotations__)
        more = options(settings, "client_options", known={"tenant", "database", *ClientSettings.model_fields})
        self._place = {k: more.pop(k) for k in ("tenant", "database") if k in more}
        # Without a value the client accepts every certificate.
        ours = {
            "anonymized_telemetry": False,
            "chroma_server_ssl_verify": (trusted() or True) if settings.tls_verify else False,
        }
        if settings.pool_size:
            ours["chroma_http_max_connections"] = settings.pool_size
        with reading("client_options"):
            self._options = ClientSettings(**(ours | more))
        self._headers = {"x-chroma-token": settings.api_key.get_secret_value()} if settings.api_key else {}
        self._client: Any = None

    async def start(self, dimensions: int) -> None:
        secure = self._url.scheme == "https"
        self._client = await chromadb.AsyncHttpClient(
            host=self._url.hostname or "localhost",
            port=self._url.port or (443 if secure else 80),
            ssl=secure,
            headers=self._headers,
            settings=self._options,
            **self._place,
        )
        metric = METRICS[self._s.metric]
        wanted = {"space": metric} | self._build | self._change
        self._chunks: Any = await self._client.get_or_create_collection(
            self._name, configuration={self._kind: wanted}, embedding_function=None
        )
        config = self._chunks.configuration_json
        kind = next(k for k in BUILD if config.get(k))
        found = config[kind] | {"index_type": kind, "metric": config[kind]["space"]}
        compare(self._s, self._build | {"index_type": self._kind, "metric": metric}, found)
        if kind == self._kind and different(self._change, found):
            await self._chunks.modify(
                configuration={kind: self._change}
            )  # Chroma has these in the index, not in the query

    def _limit(self) -> AbstractAsyncContextManager[Any]:
        """The client itself waits for ever."""
        return asyncio.timeout(self._s.timeout)

    async def upsert(self, chunks: list[Chunk]) -> None:
        async with self._limit():
            await self._chunks.upsert(
                ids=[c.id for c in chunks],
                embeddings=[c.vector for c in chunks],
                documents=[c.text for c in chunks],
                metadatas=[
                    {"kb": c.knowledge_base_id, "doc": c.document_id, "source": c.source} for c in chunks
                ],
            )

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        kbs: dict[str, Any] = {"kb": {"$in": knowledge_base_ids}}
        async with self._limit():
            reply = await self._chunks.query(
                query_embeddings=[vector],
                n_results=limit,
                where=kbs if documents is None else {"$and": [kbs, {"doc": {"$in": documents}}]},
                include=["documents", "metadatas", "distances"],
            )
        rows = zip(reply["documents"][0], reply["metadatas"][0], reply["distances"][0], strict=True)
        score = closeness if self._s.metric == "l2" else lambda d: 1 - d  # for the dot product too
        return [
            SearchHit(meta["doc"], text, meta["source"], score(distance)) for text, meta, distance in rows
        ]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        where: dict[str, Any] = {"kb": knowledge_base_id}
        if document_id:
            where = {"$and": [where, {"doc": document_id}]}
        async with self._limit():
            await self._chunks.delete(where=where)

    async def ping(self) -> None:
        async with self._limit():
            await self._client.heartbeat()

    async def close(self) -> None: ...
