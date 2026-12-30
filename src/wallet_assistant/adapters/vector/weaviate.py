from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict
from typing import Any
from urllib.parse import urlsplit

import weaviate
from weaviate.classes.config import (
    Configure,
    ConsistencyLevel,
    DataType,
    Property,
    Reconfigure,
    VectorDistances,
)
from weaviate.classes.data import DataObject
from weaviate.classes.init import AdditionalConfig, Auth
from weaviate.classes.query import Filter, MetadataQuery
from weaviate.config import GrpcConfig
from weaviate.exceptions import UnexpectedStatusCodeError

from wallet_assistant.adapters.vector.options import (
    closeness,
    compare,
    different,
    index_type,
    options,
    reading,
    refuse,
    trusted,
)
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": VectorDistances.COSINE, "dot": VectorDistances.DOT, "l2": VectorDistances.L2_SQUARED}
INDEXES: dict[str, Any] = {
    n: getattr(Configure.VectorIndex, n) for n in ("hnsw", "flat", "dynamic", "hfresh")
}
PARTS: dict[str, Any] = {n: getattr(Configure, n) for n in ("replication", "sharding", "inverted_index")}
CLIENT = ("headers", "skip_init_checks", "connection", "proxies", "timeout", "trust_env", "channel_options")


def _index(kind: str, distance: VectorDistances, given: dict[str, Any]) -> Any:
    """`given` has the names of the arguments of `Configure.VectorIndex.<kind>()`."""
    given = {**given, "distance_metric": distance}
    if quantizer := given.get("quantizer"):
        rest = dict(quantizer)
        given["quantizer"] = getattr(Configure.VectorIndex.Quantizer, rest.pop("type", "none"))(**rest)
    if kind == "dynamic":
        given |= {inner: _index(inner, distance, given.get(inner, {})) for inner in ("hnsw", "flat")}
    return INDEXES[kind](**given)


def _together(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """`dynamic` holds the parameters of two indexes, one level deeper."""
    return a | {k: _together(a.get(k, {}), v) if isinstance(v, dict) else v for k, v in b.items()}


def _change(kind: str, given: dict[str, Any]) -> Any:
    inner = {k: _change(k, v) if k in INDEXES else v for k, v in given.items()}
    return getattr(Reconfigure.VectorIndex, kind)(**inner)


class WeaviateStore:
    """The URL is the HTTP address. gRPC is expected on the same host; its port is `?grpc_port=`, 50051 by default."""

    def __init__(self, settings: VectorSettings) -> None:
        self._s = settings
        self._name = (
            settings.collection[:1].upper() + settings.collection[1:]
        )  # Weaviate wants a capital letter
        only_ca = "its client can only be given an authority, in tls.ca_file"
        refuse(settings, cert_file=only_ca, tls_verify=only_ca)
        self._kind = index_type(settings, "hnsw", *INDEXES)
        with reading("index_params"):
            given = options(settings, "index_params", taken=("distance_metric",))
            self._config = _index(
                self._kind, METRICS[settings.metric], _together(given, settings.search_params)
            )
        with reading("collection_params"):
            given = options(settings, "collection_params", known=(*PARTS, "consistency_level"))
            level = given.pop("consistency_level", None)
            self._consistency = ConsistencyLevel(level.upper()) if level else None
            self._parts = {f"{k}_config": PARTS[k](**v) for k, v in given.items()}
        with reading("search_params"):
            change = _change(self._kind, settings.search_params)
            self._change = (
                Reconfigure.Vectors.update(name="default", vector_index_config=change)
                if settings.search_params
                else None
            )
        url = urlsplit(settings.url.get_secret_value())
        secure, host = url.scheme == "https", url.hostname or "localhost"
        login: Any = settings.api_key.get_secret_value() if settings.api_key else None
        if not login and settings.username and settings.password:
            login = Auth.client_password(settings.username, settings.password.get_secret_value())
        more = options(settings, "client_options", known=CLIENT)
        first = {k: more.pop(k) for k in ("headers", "skip_init_checks") if k in more}
        # The client looks for certificates and proxies in the environment only when told to.
        config: dict[str, Any] = {"trust_env": secure and trusted() is not None}
        if settings.timeout:
            config["timeout"] = {"query": settings.timeout, "insert": settings.timeout}
        if size := settings.pool_size:
            config["connection"] = {"session_pool_connections": size, "session_pool_maxsize": size}
        if channel := more.pop("channel_options", None):
            config["grpc_config"] = GrpcConfig(channel_options=list(channel.items()))
        with reading("client_options"):
            additional = AdditionalConfig(**(config | more))
        self._client = weaviate.use_async_with_custom(
            http_host=host,
            http_port=url.port or (443 if secure else 80),
            http_secure=secure,
            grpc_host=host,
            grpc_port=int(url.query.removeprefix("grpc_port=") or 50051),
            grpc_secure=secure,
            auth_credentials=login,
            additional_config=additional,
            **first,
        )

    @property
    def _chunks(self) -> Any:
        chunks = self._client.collections.use(self._name)
        return chunks.with_consistency_level(self._consistency) if self._consistency else chunks

    async def start(self, dimensions: int) -> None:
        await self._client.connect()
        if await self._client.collections.exists(self._name):
            found = await self._compare()
            if self._change and different(self._s.search_params, found):
                await self._apply()
        else:
            await self._create()

    async def _apply(self) -> None:
        """Weaviate has the search parameters in the index, not in the query. It takes no writes for the moment of a change."""
        config = self._client.collections.use(self._name).config
        await config.update(vector_config=self._change)
        async with asyncio.timeout(60):
            while any(str(s.status) != "READY" for s in await config.get_shards()):  # noqa: ASYNC110
                await asyncio.sleep(0.1)

    async def _create(self) -> None:
        try:
            await self._client.collections.create(
                self._name,
                vector_config=Configure.Vectors.self_provided(vector_index_config=self._config),
                properties=[
                    Property(
                        name=n,
                        data_type=DataType.TEXT,
                        index_searchable=False,
                        index_filterable=n in ("kb", "doc"),
                    )
                    for n in ("kb", "doc", "text", "source")
                ],
                **self._parts,
            )
        except UnexpectedStatusCodeError:
            if not await self._client.collections.exists(self._name):  # another process created it first
                raise

    async def _compare(self) -> dict[str, Any]:
        config: Any = await self._client.collections.use(self._name).config.get()
        index = config.vector_config["default"].vector_index_config
        found = asdict(index) | {"index_type": index.vector_index_type(), "metric": index.distance_metric}
        if getattr(index, "quantizer", None):  # a dynamic index has them one level deeper
            found["quantizer"]["type"] = type(index.quantizer).__name__.strip("_")[:2]
        found |= {k: asdict(getattr(config, f"{k}_config")) for k in PARTS}
        parts = {k: v for k, v in self._s.collection_params.items() if k in PARTS}
        compare(
            self._s,
            self._s.index_params | parts | {"index_type": self._kind, "metric": METRICS[self._s.metric]},
            found,
        )
        return found

    async def upsert(self, chunks: list[Chunk]) -> None:
        reply = await self._chunks.data.insert_many(
            [
                DataObject(
                    uuid=uuid.uuid5(uuid.NAMESPACE_OID, c.id),
                    vector=c.vector,
                    properties={
                        "kb": c.knowledge_base_id,
                        "doc": c.document_id,
                        "text": c.text,
                        "source": c.source,
                    },
                )
                for c in chunks
            ]
        )
        if reply.has_errors:
            raise RuntimeError(f"weaviate refused {len(reply.errors)} of {len(chunks)} chunks")

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        where = Filter.by_property("kb").contains_any(knowledge_base_ids)
        reply = await self._chunks.query.near_vector(
            vector,
            limit=limit,
            filters=where if documents is None else where & Filter.by_property("doc").contains_any(documents),
            return_metadata=MetadataQuery(distance=True),
        )
        return [
            SearchHit(
                str(o.properties["doc"]), str(o.properties["text"]), str(o.properties["source"]),
                self._score(o.metadata.distance or 0),
            )
            for o in reply.objects
        ]  # fmt: skip

    def _score(self, distance: float) -> float:
        if self._s.metric == "l2":
            return closeness(distance)
        return -distance if self._s.metric == "dot" else 1 - distance

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        where = Filter.by_property("kb").equal(knowledge_base_id)
        if document_id:
            where = where & Filter.by_property("doc").equal(document_id)
        # One call deletes at most the server's QUERY_MAXIMUM_RESULTS objects.
        while (done := await self._chunks.data.delete_many(where=where)).matches:
            if done.failed:
                raise RuntimeError(f"weaviate could not delete {done.failed} passages")

    async def ping(self) -> None:
        if not await self._client.is_ready():
            raise ConnectionError("weaviate is not ready")

    async def close(self) -> None:
        await self._client.close()
