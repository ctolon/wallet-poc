"""Settings of the vector stores that need no server: what is refused, how scores are read, and TLS."""

from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import logging
import ssl
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from wallet_assistant.adapters import tls
from wallet_assistant.adapters.extras import MissingPackage
from wallet_assistant.adapters.registry import ADAPTERS, load
from wallet_assistant.adapters.vector.options import closeness, compare, from_lucene
from wallet_assistant.config.settings import VectorSettings


def adapter(name: str) -> Any:
    if name not in ADAPTERS["vector"]:
        pytest.skip(f"this project has no {name}")
    try:
        return load("vector", name)
    except MissingPackage as e:
        pytest.skip(str(e))


REFUSED: list[tuple[str, dict[str, Any], str]] = [
    ("milvus", {"pool_size": 5}, "pool_size does not work with milvus"),
    ("milvus", {"client_options": {"max_connections": 5}}, "client_options has no max_connections"),
    ("pgvector", {"username": "ada"}, "username does not work with pgvector: it is part of vector.url"),
    ("pgvector", {"tls_verify": False}, "sslmode"),
    ("pgvector", {"index_type": "disk"}, "index_type disk does not work with pgvector; it has hnsw, ivfflat"),
    ("pgvector", {"index_type": "flat", "index_params": {"m": 8}}, "no index to build"),
    (
        "pgvector",
        {"index_type": "diskann", "collection_params": {"type": "halfvec"}},
        "diskann index does not work with halfvec",
    ),
    ("pgvector", {"index_type": "diskann", "search_params": {"probes": 5}}, "search_params has no probes"),
    ("pgvector", {"client_options": {"pool_sise": 5}}, "client_options.*pool_sise"),
    ("qdrant", {"index_params": {"lists": 5}}, "index_params.*lists"),
    ("qdrant", {"search_params": {"probes": 5}}, "search_params.*probes"),
    ("qdrant", {"index_type": "ivf"}, "it has hnsw, flat"),
    ("elasticsearch", {"search_params": {"filter": {}}}, "cannot contain filter"),
    ("elasticsearch", {"client_options": {"pool": 5}}, "client_options.*pool"),
    ("opensearch", {"index_type": "ivf"}, "trained model"),
    ("opensearch", {"api_key": "x"}, "vector.username"),
    ("opensearch", {"client_options": {"pool": 5}}, "client_options has no pool"),
    ("weaviate", {"index_params": {"m": 5}}, "index_params.*'m'"),
    ("weaviate", {"search_params": {"ef_construction": 5}}, "search_params.*ef_construction"),
    ("weaviate", {"collection_params": {"shards": 5}}, "collection_params has no shards"),
    ("weaviate", {"cert_file": "client.pem"}, "cert_file does not work with weaviate"),
    ("chroma", {"index_params": {"m": 5}}, "index_params has no m"),
    ("chroma", {"collection_params": {"replicas": 2}}, "collection_params does not work with chroma"),
    ("redis", {"index_params": {"TYPE": "INT8"}}, "TYPE is one of"),
    ("redis", {"index_type": "flat", "search_params": {"ef_runtime": 5}}, "search_params has no EF_RUNTIME"),
    ("redis", {"url": "redis://localhost", "tls_verify": False}, "vector.url has no TLS"),
    ("mongodb", {"search_params": {"probes": 5}}, "search_params has no probes"),
    ("mongodb", {"client_options": {"poolSize": 5}}, "client_options.*poolSize"),
    ("pinecone", {"tls_verify": False, "api_key": "x"}, "tls_verify does not work with pinecone"),
    ("pinecone", {"index_type": "hnsw", "api_key": "x"}, "chooses and tunes the index itself"),
    ("pinecone", {"search_params": {"ef": 5}, "api_key": "x"}, "search_params has no ef"),
]


@pytest.mark.parametrize(
    ("name", "given", "told"), REFUSED, ids=[f"{r[0]}-{i}" for i, r in enumerate(REFUSED)]
)
async def test_what_a_store_cannot_do_is_refused(name: str, given: dict[str, Any], told: str) -> None:
    make = adapter(name)
    urls = {
        "pgvector": "postgresql://localhost/x",
        "redis": "rediss://localhost",
        "mongodb": "mongodb://localhost",
    }
    with pytest.raises(ValueError, match=f"(?s){told}"):
        make(VectorSettings(**({"backend": name, "url": urls.get(name, "https://localhost")} | given)))


def test_a_key_needs_its_certificate() -> None:
    with pytest.raises(ValueError, match="cert_file"):
        VectorSettings(key_file="key.pem")


async def test_pgvector_tells_about_too_many_dimensions(caplog: pytest.LogCaptureFixture) -> None:
    make, url = adapter("pgvector"), "postgresql://localhost/x"
    for given, dimensions, message in (
        ({"index_type": "hnsw"}, 3072, "holds 2000 dimensions, not 3072.*halfvec"),
        ({"index_type": "ivfflat", "collection_params": {"type": "halfvec"}}, 4096, "holds 4000 dimensions"),
    ):
        store = make(VectorSettings(backend="pgvector", url=url, **given))  # type: ignore[arg-type]
        with pytest.raises(ValueError, match=message):
            await store.start(dimensions)
    assert make(VectorSettings(backend="pgvector", url=url))._fits(2000) and not caplog.messages  # type: ignore[arg-type]
    assert not make(VectorSettings(backend="pgvector", url=url))._fits(3072)  # type: ignore[arg-type]
    assert "every search reads all passages" in caplog.text


def test_scores_mean_the_same_everywhere() -> None:
    assert closeness(0) == 1 > closeness(0.5) > closeness(4) > 0
    assert [from_lucene("cosine", s) for s in (1, 0.5, 0)] == [1, 0, -1]
    for dot in (3.0, 0.5, 0.0, -0.5, -3.0):
        reported = dot + 1 if dot >= 0 else 1 / (1 - dot)  # as Lucene writes a dot product
        assert from_lucene("dot", reported) == pytest.approx(dot)


def test_an_existing_index_is_compared(caplog: pytest.LogCaptureFixture) -> None:
    s = VectorSettings(collection="passages")
    with caplog.at_level(logging.WARNING):
        compare(
            s,
            {"metric": "l2", "Index": {"m": 16, "disk": True, "new": 1}},
            {"metric": "L2", "index": {"M": "16", "disk": "true"}, "other": 1},
        )
        assert not caplog.messages
        compare(s, {"index": {"m": 16}}, {"index": {"m": 8}})
    assert "passages was created with other settings, which stay: index.m is 8.0, not 16.0" in caplog.text
    with pytest.raises(ValueError, match=r"another vector\.metric"):
        compare(s, {"metric": "l2"}, {"metric": "cosine"})


class Certificates:
    """An authority of our own, with a certificate for the server and one for the client."""

    def __init__(self, folder: Path) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        def name(text: str) -> x509.Name:
            return x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, text)])

        now, authority = dt.datetime.now(dt.UTC), ec.generate_private_key(ec.SECP256R1())
        for serial, who in enumerate(("authority", "server", "client"), 1):
            key = authority if who == "authority" else ec.generate_private_key(ec.SECP256R1())
            places = x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            )
            made = (
                x509.CertificateBuilder(
                    name("authority"),
                    name(who),
                    key.public_key(),
                    serial,
                    now - dt.timedelta(days=1),
                    now + dt.timedelta(days=1),
                )
                .add_extension(x509.BasicConstraints(ca=who == "authority", path_length=None), critical=True)
                .add_extension(places, critical=False)
                .add_extension(
                    x509.KeyUsage(
                        True, False, False, False, False, who == "authority", who == "authority", False, False
                    ),
                    critical=True,
                )
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(
                    x509.AuthorityKeyIdentifier.from_issuer_public_key(authority.public_key()), critical=False
                )
                .sign(authority, hashes.SHA256())
            )
            pem = made.public_bytes(serialization.Encoding.PEM)
            pem += key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            (folder / f"{who}.pem").write_bytes(pem)
        self.authority, self.server, self.client = (
            str(folder / f"{x}.pem") for x in ("authority", "server", "client")
        )


STORES = {"milvus": "https", "qdrant": "https", "elasticsearch": "https", "opensearch": "https", "weaviate": "https", "chroma": "https", "redis": "rediss", "mongodb": "mongodb", "pinecone": "https"}  # fmt: skip


@pytest.mark.parametrize("name", STORES)
async def test_tls(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that only shakes hands: it is refused without our authority, accepted with it, and sees our certificate."""
    make, files, seen = adapter(name), Certificates(tmp_path), list[str]()

    async def connected(_: Any, writer: asyncio.StreamWriter) -> None:
        shown: Any = writer.get_extra_info("peercert")
        seen.append(shown["subject"][0][0][1] if shown else "nobody")
        writer.close()

    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=files.authority)
    context.load_cert_chain(files.server)
    context.verify_mode = ssl.CERT_OPTIONAL
    context.set_alpn_protocols(["h2", "http/1.1"] if name == "milvus" else ["http/1.1"])

    async def visit(**given: Any) -> list[str]:
        seen.clear()
        if name == "chroma":  # it keeps one connection pool for every client of an event loop
            from chromadb.api.async_fastapi import AsyncFastAPI

            AsyncFastAPI._clients.clear()
        url = f"{STORES[name]}://localhost:{port}" + ("/?tls=true" if name == "mongodb" else "")
        store = make(
            VectorSettings(backend=name, url=url, api_key="x" if name == "pinecone" else None, **given)
        )  # type: ignore[arg-type]
        with suppress(Exception):
            await asyncio.wait_for(store.start(8), 3)
        with suppress(Exception):
            await store.close()
        return list(seen)

    for variable in tls.VARIABLES:
        monkeypatch.setenv(variable, "")
    async with await asyncio.start_server(connected, "127.0.0.1", 0, ssl=context) as server:
        port = server.sockets[0].getsockname()[1]
        assert await visit() == []
        if name not in ("milvus", "weaviate", "pinecone"):
            assert "nobody" in await visit(tls_verify=False)
        tls.trust(files.authority)
        if name in ("weaviate", "chroma", "pinecone"):
            assert "nobody" in await visit()
        else:
            assert "client" in await visit(cert_file=files.client)
