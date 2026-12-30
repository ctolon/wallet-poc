from __future__ import annotations

import asyncio
import json
from typing import Any

import certifi
from pymilvus import AsyncMilvusClient, DataType, MilvusException

from wallet_assistant.adapters.vector.options import closeness, compare, options, refuse, trusted, uses_tls
from wallet_assistant.application.ports import Chunk, SearchHit
from wallet_assistant.config.settings import VectorSettings

METRICS = {"cosine": "COSINE", "dot": "IP", "l2": "L2"}
CLIENT = ("db_name", "grpc_compression", "grpc_options", "secure", "server_name", "server_pem_path")
LOAD = ("replica_number", "resource_groups", "priority")
CREATE = ("consistency_level", "num_shards", "properties")
GRAPH, SMALLER = ("M", "efConstruction"), ("refine", "refine_type")
# What an index is built and searched with. Milvus takes any other name too, and makes nothing of it.
INDEXES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "AUTOINDEX": ((), ("ef", "level")),
    "FLAT": ((), ()),
    "HNSW": (GRAPH, ("ef",)),
    "HNSW_SQ": ((*GRAPH, "sq_type", *SMALLER), ("ef", "refine_k")),
    "HNSW_PQ": ((*GRAPH, "m", "nbits", *SMALLER), ("ef", "refine_k")),
    "HNSW_PRQ": ((*GRAPH, "m", "nbits", "nrq", *SMALLER), ("ef", "refine_k")),
    "IVF_FLAT": (("nlist",), ("nprobe",)),
    "IVF_SQ8": (("nlist",), ("nprobe",)),
    "IVF_PQ": (("nlist", "m", "nbits"), ("nprobe",)),
    "IVF_RABITQ": (("nlist", *SMALLER), ("nprobe", "rbq_bits_query", "refine_k")),
    "SCANN": (("nlist", "with_raw_data"), ("nprobe", "reorder_k")),
    "DISKANN": ((), ("search_list",)),
}


class MilvusStore:
    def __init__(self, settings: VectorSettings) -> None:
        self._s, self._name = settings, settings.collection
        refuse(
            settings,
            pool_size="all requests share one gRPC connection",
            tls_verify="gRPC always checks the certificate; name its authority in tls.ca_file",
        )
        uses_tls(settings)
        self._metric = METRICS[settings.metric]
        self._type = (settings.index_type or "AUTOINDEX").upper()
        # An index that is not in the list goes to Milvus unchecked: it refuses types it does not have.
        build, search = INDEXES.get(self._type, (settings.index_params, settings.search_params))
        self._build = options(settings, "index_params", known={*build, "mmap.enabled"})
        self._search = options(settings, "search_params", known={*search, "hints"})
        token = settings.api_key.get_secret_value() if settings.api_key else ""
        if not token and settings.username and settings.password:
            token = f"{settings.username}:{settings.password.get_secret_value()}"
        self._options: dict[str, Any] = {
            "uri": settings.url.get_secret_value(),
            "token": token,
            "timeout": settings.timeout,
        }
        if settings.cert_file:
            self._options |= {
                "client_pem_path": settings.cert_file,
                "client_key_path": settings.key_file or settings.cert_file,
                "ca_pem_path": trusted() or certifi.where(),
            }
        self._options |= options(settings, "client_options", known=CLIENT)
        given = options(settings, "collection_params", known=(*CREATE, *LOAD))
        self._load = {k: v for k, v in given.items() if k in LOAD}
        self._create: dict[str, Any] = {"consistency_level": "Strong"} | {
            k: v for k, v in given.items() if k in CREATE
        }

    async def start(self, dimensions: int) -> None:
        for attempt in range(30):  # Milvus reports healthy before its proxy accepts connections
            try:
                self._client = AsyncMilvusClient(**self._options)
                exists = await self._client.has_collection(self._name, timeout=self._s.timeout)
                break
            except MilvusException:
                if attempt == 29:
                    raise
                await asyncio.sleep(1)
        index = self._client.prepare_index_params()
        index.add_index("vector", index_type=self._type, metric_type=self._metric, params=self._build)
        if not exists:
            schema = self._client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
            schema.add_field("kb", DataType.VARCHAR, max_length=64)
            schema.add_field("doc", DataType.VARCHAR, max_length=64)
            schema.add_field("text", DataType.VARCHAR, max_length=16384)
            schema.add_field("source", DataType.VARCHAR, max_length=1024)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=dimensions)
            other = self._client.prepare_index_params()
            other.add_index("kb", index_type="INVERTED")
            # Creating an identical collection twice is accepted, so processes may start together.
            await self._client.create_collection(self._name, schema=schema, **self._create)
            await self._client.create_index(self._name, other)
        found: Any = await self._client.describe_index(self._name, "vector") if exists else None
        if found:
            wanted = (
                {"metric": self._metric, "index_type": self._type}
                if self._s.index_type
                else {"metric": self._metric}
            )
            compare(self._s, wanted | self._build, found | {"metric": found["metric_type"]})
        else:  # also after a start that failed because of a wrong index parameter
            await self._client.create_index(self._name, index)
        await self._client.load_collection(self._name, **self._load)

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
        await self._client.upsert(self._name, rows, timeout=self._s.timeout)

    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        reply = await self._client.search(
            self._name,
            [vector],
            filter=f"kb in {json.dumps(knowledge_base_ids)}"
            + ("" if documents is None else f" and doc in {json.dumps(documents)}"),
            limit=limit,
            output_fields=["doc", "text", "source"],
            search_params={"metric_type": self._metric, "params": self._search},
            timeout=self._s.timeout,
        )
        return [
            SearchHit(
                h["entity"]["doc"], h["entity"]["text"], h["entity"]["source"], self._score(h["distance"])
            )
            for h in reply[0]
        ]

    def _score(self, distance: float) -> float:
        return closeness(distance) if self._s.metric == "l2" else distance

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None:
        where = f"kb == {json.dumps(knowledge_base_id)}"
        if document_id:
            where += f" and doc == {json.dumps(document_id)}"
        await self._client.delete(self._name, filter=where, timeout=self._s.timeout)

    async def ping(self) -> None:
        await self._client.list_collections(timeout=self._s.timeout)

    async def close(self) -> None:
        await self._client.close()
