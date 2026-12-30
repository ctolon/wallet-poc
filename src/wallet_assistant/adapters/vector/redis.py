from __future__ import annotations

from typing import Any

import numpy as np
from redis.asyncio import BlockingConnectionPool, ConnectionPool, Redis
from redis.commands.search.field import TagField, VectorField
from redis.commands.search.index_definition import IndexDefinition, IndexType
from redis.commands.search.query import Query
from redis.exceptions import ResponseError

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

METRICS = {"cosine": "COSINE", "dot": "IP", "l2": "L2"}
NUMBERS: dict[str, Any] = {"FLOAT16": np.float16, "FLOAT32": np.float32, "FLOAT64": np.float64}


FOR_ALL = {"HYBRID_POLICY", "BATCH_SIZE"}
SEARCH = {
    "FLAT": FOR_ALL,
    "HNSW": {*FOR_ALL, "EF_RUNTIME", "EPSILON"},
    "SVS-VAMANA": {*FOR_ALL, "SEARCH_WINDOW_SIZE", "EPSILON", "USE_SEARCH_HISTORY", "SEARCH_BUFFER_CAPACITY"},
}


def _is(field: str, *values: str) -> str:
    return "@" + field + ":{" + "|".join(v.replace("-", "\\-") for v in values) + "}"


def _pairs(reply: Any) -> dict[str, Any]:
    def text(x: Any) -> Any:
        return x.decode() if isinstance(x, bytes) else x

    pairs = reply.items() if isinstance(reply, dict) else zip(reply[::2], reply[1::2], strict=False)
    return {text(k): text(v) for k, v in pairs}


class RedisVectorStore:
    """The search engine built into Redis 8."""

    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        refuse(
            settings,
            api_key="it signs in with vector.username and vector.password",
            collection_params="it has none",
        )
        uses_tls(settings)
        self._algorithm = index_type(settings, "hnsw", "hnsw", "flat", "svs-vamana").upper()
        self._build = {"TYPE": "FLOAT32"} | options(
            settings, "index_params", taken=("DIM", "DISTANCE_METRIC"), upper=True
        )
        if self._build["TYPE"] not in NUMBERS:
            raise ValueError(
                f"vector.index_params: TYPE is one of {', '.join(NUMBERS)}, not {self._build['TYPE']}"
            )
        # Redis itself looks at them only when a search finds something.
        self._tuning = options(settings, "search_params", known=SEARCH[self._algorithm], upper=True)
        more: dict[str, Any] = {}
        if settings.username:
            more["username"] = settings.username
        if settings.password:
            more["password"] = settings.password.get_secret_value()
        if settings.timeout:
            more["socket_timeout"] = settings.timeout
        if settings.pool_size:
            more["max_connections"] = settings.pool_size
        if settings.cert_file:
            more |= {
                "ssl_certfile": settings.cert_file,
                "ssl_keyfile": settings.key_file or settings.cert_file,
            }
        if not settings.tls_verify:
            more |= {"ssl_cert_reqs": "none", "ssl_check_hostname": False}
        more |= options(settings, "client_options")
        # With a limit a request waits for a free connection. The usual pool would refuse it.
        pool = BlockingConnectionPool if "max_connections" in more else ConnectionPool
        with reading("client_options"):
            self._redis: Any = Redis.from_pool(pool.from_url(settings.url.get_secret_value(), **more))
        self._index = self._redis.ft(self._name)

    async def start(self, dimensions: int) -> None:
        space = self._build | {"DIM": dimensions, "DISTANCE_METRIC": METRICS[self._s.metric]}
        fields = [TagField("kb"), TagField("doc"), VectorField("vector", self._algorithm, space)]
        definition = IndexDefinition(prefix=[f"{self._name}:"], index_type=IndexType.HASH)
        try:
            await self._index.create_index(fields, definition=definition)
        except ResponseError as e:
            if "exists" not in str(e).lower():
                raise
            await self._compare()
        if self._tuning:  # a wrong value shows here, not at the first question
            await self._nearest("*", [1.0] * dimensions, 1)

    async def _compare(self) -> None:
        """FT.INFO is a list of names and values, with one more such list for every field."""
        reply = await self._redis.execute_command("FT.INFO", self._name)
        fields = _pairs(reply)["attributes"]
        found = next(f for f in map(_pairs, fields) if f["type"] == "VECTOR")
        found |= {
            "metric": found["distance_metric"],
            "index_type": found["algorithm"],
            "type": found["data_type"],
        }
        build = self._build
        if str(found.get("compression", "")).startswith(
            "GlobalSQ"
        ):  # what Redis takes when the processor is not from Intel
            build = {k: v for k, v in build.items() if k != "COMPRESSION"}
        compare(self._s, build | {"metric": METRICS[self._s.metric], "index_type": self._algorithm}, found)

    def _bytes(self, vector: list[float]) -> bytes:
        return np.asarray(vector, dtype=NUMBERS[self._build["TYPE"]]).tobytes()

    async def upsert(self, chunks: list[Chunk]) -> None:
        async with self._redis.pipeline(transaction=False) as p:
            for c in chunks:
                p.hset(
                    f"{self._name}:{c.id}",
                    mapping={"kb": c.knowledge_base_id, "doc": c.document_id, "text": c.text, "source": c.source, "vector": self._bytes(c.vector)},
                )  # fmt: skip
            await p.execute()

    async def _nearest(self, where: str, vector: list[float], limit: int) -> Any:
        tuning = "".join(f"{name} {value} " for name, value in self._tuning.items())
        query = (
            Query(f"{where}=>[KNN {int(limit)} @vector $v {tuning}AS distance]")
            .return_fields("doc", "text", "source", "distance").sort_by("distance").paging(0, limit).dialect(2)
        )  # fmt: skip
        return await self._index.search(query, query_params={"v": self._bytes(vector)})

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        where = _is("kb", *knowledge_base_ids) + ("" if documents is None else " " + _is("doc", *documents))
        found = await self._nearest(f"({where})", vector, limit)
        score = closeness if self._s.metric == "l2" else lambda d: 1 - d  # for the dot product too
        return [SearchHit(d.doc, d.text, d.source, score(float(d.distance))) for d in found.docs]

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        query = _is("kb", knowledge_base_id)
        if document_id:
            query += " " + _is("doc", document_id)
        while keys := [
            d.id for d in (await self._index.search(Query(query).no_content().paging(0, 500))).docs
        ]:
            await self._redis.delete(*keys)

    async def ping(self) -> None:
        await self._redis.ping()

    async def close(self) -> None:
        await self._redis.aclose()
