"""Containers that need more than an image name."""

from __future__ import annotations

import socket
import time
from contextlib import contextmanager
from typing import Any

import httpx
from testcontainers.core.container import DockerContainer


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def kafka() -> Any:
    port = free_port()  # Kafka tells clients its own address, so the port must be known before it starts
    env = {
        "KAFKA_NODE_ID": "1", "KAFKA_PROCESS_ROLES": "broker,controller", "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@localhost:9093",
        "KAFKA_LISTENERS": "PLAINTEXT://0.0.0.0:9092,CONTROLLER://0.0.0.0:9093", "KAFKA_ADVERTISED_LISTENERS": f"PLAINTEXT://127.0.0.1:{port}",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "PLAINTEXT:PLAINTEXT,CONTROLLER:PLAINTEXT", "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1", "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0", "KAFKA_HEAP_OPTS": "-Xmx512m",
    }  # fmt: skip
    container = DockerContainer("apache/kafka:4.4.0").with_bind_ports(9092, port)
    for k, v in env.items():
        container = container.with_env(k, v)
    with container as c:
        deadline = time.time() + 60
        while "Kafka Server started" not in c.get_logs()[0].decode():
            if time.time() > deadline:
                raise TimeoutError("kafka did not start")
            time.sleep(0.3)
        yield f"127.0.0.1:{port}"


@contextmanager
def http_service(
    image: str,
    port: int,
    ready: str,
    *,
    env: dict[str, str] | None = None,
    command: str | None = None,
    seconds: int = 90,
    below: int = 400,  # answers under this status mean it is up
    extra_ports: tuple[int, ...] = (),
    tmpfs: tuple[str, str] | None = None,
    **kwargs: Any,
) -> Any:
    container = DockerContainer(image, **kwargs).with_exposed_ports(port, *extra_ports)
    for k, v in (env or {}).items():
        container = container.with_env(k, v)
    if command:
        container = container.with_command(command)
    if tmpfs:
        container = container.with_tmpfs_mount(*tmpfs)
    with container as c:
        base = f"http://{c.get_container_host_ip()}"
        deadline = time.time() + seconds
        while True:
            try:
                if (
                    httpx.get(
                        f"{base}:{c.get_exposed_port(extra_ports[0] if extra_ports else port)}{ready}",
                        timeout=2,
                    ).status_code
                    < below
                ):
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                raise TimeoutError(f"{image} did not become ready:\n{c.get_logs()[0].decode()[-3000:]}")
            time.sleep(0.3)
        yield f"{base}:{c.get_exposed_port(port)}"


@contextmanager
def weaviate() -> Any:
    env = {
        "AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED": "true",
        "PERSISTENCE_DATA_PATH": "/var/lib/weaviate",
        "CLUSTER_HOSTNAME": "node1",
        "DISABLE_TELEMETRY": "true",
    }
    grpc = free_port()
    container = (
        DockerContainer("semitechnologies/weaviate:1.39.4")
        .with_exposed_ports(8080)
        .with_bind_ports(50051, grpc)
    )
    for k, v in env.items():
        container = container.with_env(k, v)
    with container as c:
        url = f"http://127.0.0.1:{c.get_exposed_port(8080)}"
        deadline = time.time() + 60
        while True:
            try:
                if httpx.get(f"{url}/v1/.well-known/ready", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                raise TimeoutError("weaviate did not start")
            time.sleep(0.3)
        yield f"{url}?grpc_port={grpc}"


SB_KEY = (
    "SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
)


@contextmanager
def service_bus() -> Any:
    """The emulator needs an SQL Server and fixed ports."""
    from testcontainers.core.network import Network

    env = {"ACCEPT_EULA": "Y", "MSSQL_SA_PASSWORD": "Emulator-only-1"}
    with Network() as network:
        sql = (
            DockerContainer("mcr.microsoft.com/mssql/server:2022-latest")
            .with_network(network)
            .with_network_aliases("sql")
        )
        bus = (
            DockerContainer("mcr.microsoft.com/azure-messaging/servicebus-emulator:latest")
            .with_network(network)
            .with_env("SQL_SERVER", "sql")
            .with_bind_ports(5672, 5672)
            .with_bind_ports(5300, 5300)
        )
        for k, v in env.items():
            sql, bus = sql.with_env(k, v), bus.with_env(k, v)
        with sql, bus:
            deadline = time.time() + 240
            while True:
                try:
                    if httpx.get("http://127.0.0.1:5300/health", timeout=2).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.time() > deadline:
                    raise TimeoutError(f"service bus did not start:\n{bus.get_logs()[0].decode()[-3000:]}")
                time.sleep(1)
            yield f"Endpoint=sb://localhost;{SB_KEY}"


def create_service_bus_queue(name: str) -> None:
    """The management client insists on TLS, which the emulator does not have."""
    kind = "http://schemas.microsoft.com/netservices/2010/10/servicebus/connect"
    queue = f'<QueueDescription xmlns="{kind}"><MaxDeliveryCount>10</MaxDeliveryCount></QueueDescription>'
    entry = f'<entry xmlns="http://www.w3.org/2005/Atom"><content type="application/xml">{queue}</content></entry>'
    headers = {"Content-Type": "application/atom+xml"}
    reply = httpx.put(
        f"http://127.0.0.1:5300/{name}?api-version=2021-05", content=entry, headers=headers, timeout=20
    )
    if reply.status_code not in (201, 409):
        raise RuntimeError(reply.text)


@contextmanager
def mongodb() -> Any:
    from testcontainers.core.wait_strategies import HealthcheckWaitStrategy

    container = (
        DockerContainer("mongodb/mongodb-atlas-local:9.0.7")
        .with_exposed_ports(27017)
        .with_tmpfs_mount("/data", "size=2g,mode=1777")
    )  # its search stops indexing when the disk is 90% full
    with container.waiting_for(HealthcheckWaitStrategy().with_startup_timeout(120)) as c:
        yield f"mongodb://127.0.0.1:{c.get_exposed_port(27017)}/?directConnection=true"


@contextmanager
def pinecone() -> Any:
    """Every index gets a port of its own, which has to be the same outside."""
    first = 5080
    container = DockerContainer("ghcr.io/pinecone-io/pinecone-local:latest")
    for port in range(first, first + 6):
        container = container.with_bind_ports(port, port)
    with container.with_env("PORT", str(first)).with_env("PINECONE_HOST", "localhost") as c:
        deadline = time.time() + 30
        while True:
            try:
                if httpx.get(f"http://127.0.0.1:{first}/indexes", timeout=2).status_code < 500:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                raise TimeoutError(f"pinecone did not start:\n{c.get_logs()[0].decode()[-2000:]}")
            time.sleep(0.3)
        yield f"http://127.0.0.1:{first}"
