"""Every vector store has to pass the same tests against its real server."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from typing import Any

import pytest

from tests.contract.containers import http_service, mongodb, pinecone, weaviate
from wallet_assistant.adapters.embedding.hashing import HashEmbedder
from wallet_assistant.adapters.registry import ADAPTERS, load
from wallet_assistant.application.ports import Chunk
from wallet_assistant.config.settings import EmbeddingSettings, VectorSettings
from wallet_assistant.domain.models import new_id

pytestmark = [pytest.mark.contract, pytest.mark.timeout(180)]
embedder = HashEmbedder(EmbeddingSettings(dimensions=64))


def server(name: str) -> Any:
    if url := os.environ.get(f"TEST_{name.upper()}_URL"):
        return nullcontext(url)
    if name == "qdrant":
        return http_service("qdrant/qdrant:v1.21.0", 6333, "/readyz")
    if name == "elasticsearch":
        env = {
            "discovery.type": "single-node",
            "xpack.security.enabled": "false",
            "ES_JAVA_OPTS": "-Xms1g -Xmx1g",
            "cluster.routing.allocation.disk.threshold_enabled": "false",
        }
        return http_service(
            "docker.elastic.co/elasticsearch/elasticsearch:9.6.0",
            9200,
            "/_cluster/health?wait_for_status=yellow",
            env=env,
        )
    if name == "opensearch":
        env = {
            "discovery.type": "single-node",
            "DISABLE_SECURITY_PLUGIN": "true",
            "OPENSEARCH_JAVA_OPTS": "-Xms1g -Xmx1g",
            "DISABLE_INSTALL_DEMO_CONFIG": "true",
            "cluster.routing.allocation.disk.threshold_enabled": "false",
        }
        return http_service(
            "opensearchproject/opensearch:3.10.1", 9200, "/_cluster/health?wait_for_status=yellow", env=env
        )
    if name == "weaviate":
        return weaviate()
    if name == "chroma":
        return http_service("chromadb/chroma:1.5.9", 8000, "/api/v2/heartbeat")
    if name == "mongodb":
        return mongodb()
    if name == "pinecone":
        return pinecone()
    env = {
        "ETCD_USE_EMBED": "true",
        "ETCD_DATA_DIR": "/var/lib/milvus/etcd",
        "COMMON_STORAGETYPE": "local",
        "DEPLOY_MODE": "STANDALONE",
    }
    return http_service(
        "milvusdb/milvus:v3.0.8",
        19530,
        "/healthz",
        env=env,
        command="milvus run standalone",
        extra_ports=(9091,),
        security_opt=["seccomp=unconfined"],
    )


@pytest.fixture(scope="module")
def settings_of(request: Any, database_url: str, tmp_path_factory: Any) -> Any:
    """Settings for a new collection. Every server is started once, when a test first needs it."""
    urls = {"pgvector": database_url, "memory": "", "filesystem": "", "sqlite": ""}
    with ExitStack() as running:

        def make(name: str, **changed: Any) -> VectorSettings:
            if name not in urls:
                urls[name] = (
                    request.getfixturevalue("redis_url")
                    if name == "redis"
                    else running.enter_context(server(name))
                )
            values: dict[str, Any] = {
                "path": str(tmp_path_factory.mktemp("vectors")),
                "collection": f"c_{new_id().replace('-', '')}",
            }
            return VectorSettings(
                backend=name,
                url=urls[name],
                api_key="local" if name == "pinecone" else None,
                **(values | changed),
            )  # type: ignore[arg-type]

        yield make


@pytest.fixture(scope="module", params=list(ADAPTERS["vector"]))
async def store(request: Any, settings_of: Callable[..., VectorSettings]) -> Any:
    settings = settings_of(request.param)
    s = load("vector", request.param)(settings)
    await s.start(64)
    second = load("vector", request.param)(settings)  # another process starting against existing data
    await second.start(64)
    await second.close()
    yield s
    await s.close()


async def fill(store: Any, kb: str, doc: str, texts: list[str]) -> None:
    vectors = await embedder.embed(texts)
    await store.upsert(
        [
            Chunk(f"{doc}-{i}", kb, doc, t, f"{doc}.txt", v)
            for i, (t, v) in enumerate(zip(texts, vectors, strict=True))
        ]
    )
    async with asyncio.timeout(30):  # some stores index a moment later
        # An approximate index can miss one of hundreds of nearly identical texts for good, so of many any twenty will do.
        while (
            texts[-1] not in (found := [h.text for h in await store.search([kb], vectors[-1], 20)])
            and len(found) < 20
        ):
            await asyncio.sleep(0.2)


async def search(store: Any, kbs: list[str], query: str, limit: int = 5) -> Any:
    return await store.search(kbs, (await embedder.embed([query]))[0], limit)


async def test_best_match_comes_first_with_cosine_score(store: Any) -> None:
    kb = new_id()
    await fill(
        store,
        kb,
        new_id(),
        ["the transfer fee is eight", "the yearly card fee", "opening hours of the office"],
    )
    hits = await search(store, [kb], "the yearly card fee")
    assert hits[0].text == "the yearly card fee" and hits[0].source.endswith(".txt")
    assert hits[0].score == pytest.approx(1, abs=0.01)
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
    assert len(await search(store, [kb], "card", 2)) == 2


async def test_knowledge_bases_are_separate(store: Any) -> None:
    a, b = new_id(), new_id()
    await fill(store, a, new_id(), ["shared text a"])
    await fill(store, b, new_id(), ["shared text b"])
    assert [h.text for h in await search(store, [a], "shared text")] == ["shared text a"]
    assert len(await search(store, [a, b], "shared text")) == 2
    assert await search(store, [new_id()], "shared text") == []


async def test_filter_still_finds_a_rare_knowledge_base(store: Any) -> None:
    big, small = new_id(), new_id()
    await fill(store, big, new_id(), [f"limit details {i}" for i in range(300)])
    await fill(store, small, new_id(), ["something else entirely"])
    assert len(await search(store, [small], "limit details")) == 1


async def test_only_named_documents_are_searched(store: Any) -> None:
    kb, docs = new_id(), [new_id() for _ in range(4)]
    for i, doc in enumerate(docs):
        await fill(store, kb, doc, [f"fee of the card number {i}"])
    vector = (await embedder.embed(["fee of the card number 0"]))[0]
    assert {h.document_id for h in await store.search([kb], vector, 5, docs[1:3])} == set(docs[1:3])
    assert await store.search([kb], vector, 5, [new_id()]) == []
    assert await store.search([new_id()], vector, 5, docs) == []
    many = [new_id() for _ in range(1999)]  # as many as knowledge.max_filtered_documents allows
    assert [h.document_id for h in await store.search([kb], vector, 5, [*many, docs[3]])] == [docs[3]]


async def test_writing_again_replaces(store: Any) -> None:
    kb, doc = new_id(), new_id()
    await fill(store, kb, doc, ["old"])
    await fill(store, kb, doc, ["new"])
    assert [h.text for h in await search(store, [kb], "new")] == ["new"]


async def test_delete_document_then_knowledge_base(store: Any) -> None:
    kb, one, two = new_id(), new_id(), new_id()
    await fill(store, kb, one, ["first"])
    await fill(store, kb, two, ["second"])
    await store.delete(kb, one)
    assert [h.text for h in await search(store, [kb], "first")] == ["second"]
    await store.delete(kb)
    assert await search(store, [kb], "second") == []
    await store.ping()


def there(cases: list[Any]) -> list[Any]:
    """Those of the stores this project has."""
    return [pytest.param(*c, id=f"{c[0]}-{i}") for i, c in enumerate(cases) if c[0] in ADAPTERS["vector"]]


TUNED: list[tuple[str, dict[str, Any]]] = [
    ("milvus", {"index_type": "hnsw", "metric": "dot", "index_params": {"M": 8, "efConstruction": 64}, "search_params": {"ef": 200}, "timeout": 20}),
    ("milvus", {"index_type": "ivf_flat", "metric": "l2", "index_params": {"nlist": 16}, "search_params": {"nprobe": 16}, "collection_params": {"num_shards": 2, "consistency_level": "Strong", "replica_number": 1, "properties": {"mmap.enabled": True}}}),
    ("pgvector", {"metric": "dot", "index_params": {"m": 8, "ef_construction": 40}, "search_params": {"ef_search": 200, "iterative_scan": "relaxed_order"}, "timeout": 20, "pool_size": 2}),
    ("pgvector", {"index_type": "ivfflat", "metric": "l2", "index_params": {"lists": 4}, "search_params": {"probes": 4}, "collection_params": {"type": "halfvec", "fillfactor": 80}, "client_options": {"pool_recycle": 600}}),
    ("pgvector", {"index_type": "flat"}),
    ("qdrant", {"metric": "dot", "index_params": {"m": 8, "ef_construct": 64, "on_disk": True}, "search_params": {"hnsw_ef": 200}, "timeout": 20, "pool_size": 4}),
    ("qdrant", {"metric": "l2", "index_type": "flat", "search_params": {"exact": True, "consistency": "majority"}, "collection_params": {"shard_number": 2, "on_disk": True, "datatype": "float16"}}),
    ("qdrant", {"search_params": {"quantization": {"rescore": True, "oversampling": 3}}, "collection_params": {"quantization_config": {"scalar": {"type": "int8", "always_ram": True}}}}),
    ("elasticsearch", {"index_type": "hnsw", "metric": "dot", "index_params": {"m": 8, "ef_construction": 64}, "search_params": {"num_candidates": 400}, "collection_params": {"number_of_shards": 2, "number_of_replicas": 0}, "pool_size": 4}),
    ("elasticsearch", {"index_type": "flat", "metric": "l2"}),
    ("elasticsearch", {"index_type": "bbq_hnsw", "index_params": {"rescore_vector": {"oversample": 5}}, "search_params": {"rescore_vector": {"oversample": 6}}}),
    ("opensearch", {"metric": "dot", "index_params": {"engine": "faiss", "m": 8, "ef_construction": 64}, "search_params": {"ef_search": 200}, "collection_params": {"number_of_shards": 2, "number_of_replicas": 0}, "pool_size": 4}),
    ("opensearch", {"metric": "l2", "index_type": "flat"}),
    ("opensearch", {"index_params": {"compression_level": "16x"}, "search_params": {"rescore": {"oversample_factor": 5.0}}}),
    ("weaviate", {"metric": "dot", "index_params": {"ef_construction": 64, "max_connections": 16, "quantizer": {"type": "rq", "bits": 8}}, "search_params": {"ef": 200}, "collection_params": {"replication": {"factor": 1}, "sharding": {"desired_count": 2}, "consistency_level": "one"}, "timeout": 20, "pool_size": 4}),
    ("weaviate", {"metric": "l2", "index_type": "flat"}),
    ("chroma", {"metric": "dot", "index_params": {"ef_construction": 64, "max_neighbors": 8}, "search_params": {"ef_search": 200}, "timeout": 20, "pool_size": 4}),
    ("chroma", {"metric": "l2"}),
    ("redis", {"metric": "dot", "index_params": {"m": 8, "ef_construction": 64}, "search_params": {"ef_runtime": 200}, "timeout": 20, "pool_size": 4}),
    ("redis", {"metric": "l2", "index_type": "flat", "index_params": {"TYPE": "FLOAT16"}}),
    ("redis", {"index_type": "svs-vamana", "index_params": {"GRAPH_MAX_DEGREE": 32}, "search_params": {"SEARCH_WINDOW_SIZE": 200}}),
    ("mongodb", {"metric": "dot", "index_type": "hnsw", "index_params": {"hnswOptions": {"maxEdges": 32, "numEdgeCandidates": 200}, "quantization": "binary"}, "search_params": {"numCandidates": 200}, "timeout": 20, "pool_size": 4}),
    ("mongodb", {"metric": "l2", "index_type": "flat", "search_params": {"exact": True}}),
    ("pinecone", {"metric": "dot", "collection_params": {"deletion_protection": "disabled"}, "timeout": 20, "pool_size": 4}),
    ("pinecone", {"metric": "l2"}),
]  # fmt: skip


@pytest.mark.parametrize(("name", "changed"), there(TUNED))
async def test_other_settings(name: str, changed: dict[str, Any], settings_of: Any, caplog: Any) -> None:
    """The same answers with another index, and scores that mean the same in every store."""
    settings: VectorSettings = settings_of(name, **changed)
    kb, doc, texts = (
        new_id(),
        new_id(),
        [f"{word} fee of the card" for word in ("yearly", "monthly", "hidden", "daily")],
    )
    length = (
        2 if settings.metric != "cosine" and name != "mongodb" else 1
    )  # for the dot product MongoDB wants a length of 1
    vectors = [[x * length for x in v] for v in await embedder.embed(texts)]
    s = load("vector", name)(settings)
    try:
        await s.start(64)
        await s.upsert(
            [
                Chunk(f"{doc}-{i}", kb, doc, t, "a.txt", v)
                for i, (t, v) in enumerate(zip(texts, vectors, strict=True))
            ]
        )
        second = load("vector", name)(settings)
        with caplog.at_level(logging.WARNING, "wallet_assistant"):
            await second.start(64)
        await second.close()
        assert not caplog.messages  # the settings are found again in what the store tells about its index
        asked = (await embedder.embed([texts[0]]))[0]
        async with asyncio.timeout(30):
            while len(hits := await s.search([kb], asked, 10)) < len(texts):
                await asyncio.sleep(0.2)
        assert hits[0].text == texts[0]
        for query in (asked, [-x for x in asked]):  # the second is opposite to everything
            hits = await s.search([kb], query, 10)
            assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
            for h in hits:
                assert h.score == pytest.approx(
                    expected(settings.metric, query, vectors[texts.index(h.text)]), abs=0.05
                )
        await s.delete(kb, doc)
        assert await s.search([kb], asked, 1) == []
    finally:
        await s.close()


def expected(metric: str, a: list[float], b: list[float]) -> float:
    if metric == "l2":
        return 1 / (1 + sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot if metric == "dot" else dot / (sum(x * x for x in a) * sum(y * y for y in b)) ** 0.5


WRONG: list[tuple[str, dict[str, Any]]] = [
    ("milvus", {"index_type": "hnsw", "index_params": {"M": 1}}),
    ("milvus", {"index_type": "hnswx"}),
    ("milvus", {"index_type": "hnsw", "search_params": {"nprobe": 4}}),
    ("pgvector", {"index_params": {"lists": 4}}),
    ("pgvector", {"search_params": {"probes": 4}}),
    ("pgvector", {"search_params": {"ef_search": 0}}),
    ("qdrant", {"index_params": {"ef_construct": 1}}),
    ("elasticsearch", {"index_type": "ivf"}),
    ("elasticsearch", {"index_type": "hnsw", "index_params": {"nlist": 4}}),
    ("elasticsearch", {"search_params": {"nprobe": 4}}),
    ("opensearch", {"index_params": {"nlist": 4}}),
    ("opensearch", {"index_params": {"engine": "faiss"}, "search_params": {"nprobe": 4}}),
    ("weaviate", {"index_params": {"max_connections": 1}}),
    ("chroma", {"index_type": "hnsw", "index_params": {"ef_construction": "many"}}),
    ("redis", {"index_params": {"lists": 4}}),
    ("redis", {"search_params": {"probes": 4}}),
    ("mongodb", {"index_params": {"lists": 4}}),
    ("mongodb", {"search_params": {"numCandidates": 100000}}),
]


@pytest.mark.parametrize(("name", "changed"), there(WRONG))
async def test_a_wrong_setting_stops_the_start(name: str, changed: dict[str, Any], settings_of: Any) -> None:
    settings, s = settings_of(name, **changed), None
    named = [
        *changed.get("index_params", {}),
        *changed.get("search_params", {}),
        changed.get("index_type", ""),
    ]
    try:
        with pytest.raises(Exception) as told:
            s = load("vector", name)(settings)
            await s.start(64)
        text = str(told.value).lower()
        assert any(n and n.lower().replace("_", "") in text.replace("_", "") for n in named), text
    finally:
        if s:
            await s.close()


OTHER: list[tuple[str, dict[str, Any], str]] = [
    ("milvus", {"index_type": "ivf_flat"}, "index_type"),
    ("pgvector", {"index_type": "ivfflat"}, "index_type"),
    ("qdrant", {"index_params": {"m": 5}}, "hnsw_config.m"),
    ("elasticsearch", {"index_type": "bbq_flat"}, "index_options.type"),
    ("opensearch", {"index_params": {"engine": "faiss"}}, "method.engine"),
    ("weaviate", {"index_type": "flat"}, "index_type"),
    ("chroma", {"index_params": {"max_neighbors": 5}}, "max_neighbors"),
    ("redis", {"index_type": "flat"}, "index_type"),
    ("mongodb", {"index_params": {"quantization": "binary"}}, "quantization"),
    ("pinecone", {}, ""),
]


@pytest.mark.parametrize(("name", "param"), there([("weaviate", "ef"), ("chroma", "ef_search")]))
async def test_search_parameters_of_an_existing_index_change(
    name: str, param: str, settings_of: Any, caplog: Any
) -> None:
    """These stores keep them in the index, so the start has to bring them there."""
    before = settings_of(name, search_params={param: 100})
    for value in (100, 150):
        s = load("vector", name)(before.model_copy(update={"search_params": {param: value}}))
        await s.start(64)
        await fill(s, new_id(), new_id(), ["written right after the change"])
        await s.close()
    if name == "chroma":
        s = load("vector", name)(before.model_copy(update={"search_params": {}}))
        await s.start(64)
        assert s._chunks.configuration_json["hnsw"][param] == 150
    else:
        s = load("vector", name)(before)
        await s._client.connect()
        assert (await s._compare())[param] == 150
    await s.close()
    assert not caplog.messages


@pytest.mark.parametrize(("name", "changed", "told"), there(OTHER))
async def test_an_existing_index_keeps_its_settings(
    name: str, changed: dict[str, Any], told: str, settings_of: Any, caplog: Any
) -> None:
    before = settings_of(name)
    for update in ({}, changed):
        s = load("vector", name)(before.model_copy(update=update))
        caplog.clear()
        with caplog.at_level(logging.WARNING, "wallet_assistant"):
            await s.start(64)
        await s.close()
        assert told in caplog.text if update else not caplog.messages
    if name != "pgvector":  # it computes every metric without an index
        s = load("vector", name)(before.model_copy(update={"metric": "l2"}))
        with pytest.raises(ValueError, match=r"another vector\.metric"):
            await s.start(64)
        await s.close()
