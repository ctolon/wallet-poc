"""Every queue adapter has to pass the same tests against its real broker."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Any

import pytest

from wallet_assistant.adapters.registry import ADAPTERS, load
from wallet_assistant.application.ports import Job
from wallet_assistant.config.settings import QueueSettings
from wallet_assistant.domain.models import new_id

pytestmark = [pytest.mark.contract, pytest.mark.timeout(300)]
QUEUES = list(ADAPTERS["queue"])


@pytest.fixture(scope="module", params=QUEUES)
async def broker(request: Any, database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Any:
    name = request.param
    if name == "postgres":
        from wallet_assistant.adapters.persistence.dialect import make_engine

        engine = make_engine(database_url, 10)
        yield name, "", [engine]
        await engine.dispose()
    elif name == "redis":
        from redis.asyncio import Redis

        redis = Redis.from_url(request.getfixturevalue("redis_url"))
        yield name, "", [redis]
        await redis.aclose()
    elif name == "nats":
        yield name, request.getfixturevalue("nats_url"), []
    elif name == "rabbitmq":
        if url := os.environ.get("TEST_RABBITMQ_URL"):
            yield name, url, []
            return
        from tests.contract.containers import http_service

        with http_service("rabbitmq:4.4.2-management-alpine", 5672, "/", extra_ports=(15672,)) as url:
            yield name, url.replace("http://", "amqp://guest:guest@") + "/", []
    elif name == "kafka":
        if url := os.environ.get("TEST_KAFKA_URL"):
            yield name, url, []
            return
        from tests.contract.containers import kafka

        with kafka() as url:
            yield name, url, []
    elif name == "temporal":
        from tests.contract.containers import http_service

        command = "server start-dev --ip 0.0.0.0"
        with http_service(
            "temporalio/temporal:1.11.0", 7233, "/", extra_ports=(8233,), command=command
        ) as url:
            yield name, url.replace("http://", ""), []
    elif name == "sqs":
        from tests.contract.containers import http_service

        with http_service(
            "softwaremill/elasticmq-native:1.7.1", 9324, "/?Action=ListQueues", below=500
        ) as url:
            yield name, url, []
    elif name == "pubsub":
        from tests.contract.containers import http_service

        command = "gcloud beta emulators pubsub start --host-port=0.0.0.0:8085 --project=local"
        with http_service(
            "gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators", 8085, "/", command=command
        ) as url:
            yield name, url.replace("http://", ""), []
    elif name == "service_bus":
        if url := os.environ.get("TEST_SERVICE_BUS_URL"):
            yield name, url, []
            return
        from tests.contract.containers import service_bus

        with service_bus() as url:
            yield name, url, []
    elif name == "sqlite":
        yield name, str(tmp_path_factory.mktemp("queue")), []
    else:
        yield name, "", []


@pytest.fixture(autouse=True)
def cloud(broker: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """What a cloud client expects in the environment."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    if broker[0] == "pubsub":
        monkeypatch.setenv("PUBSUB_EMULATOR_HOST", broker[1])


@asynccontextmanager
async def queue(broker: Any, topic: str | None = None, **settings: Any) -> Any:
    name, url, args = broker
    s = QueueSettings(
        backend=name,
        url=url,
        path=url,
        topic=topic or f"t-{new_id()}",
        group="g",
        project="local",
        **settings,
    )
    cls = load("queue", name)
    if name == "redis":
        cls = type("FastRedisQueue", (cls,), {"idle_ms": 300})
    if name == "service_bus":
        from tests.contract.containers import create_service_bus_queue

        create_service_bus_queue(s.topic)
    q = cls(s, *args)
    async with asyncio.timeout(30):
        await q.start()
    try:
        yield q
    finally:
        await q.close()


@asynccontextmanager
async def consuming(q: Any, handler: Any, count: int = 1) -> Any:
    tasks = [asyncio.create_task(q.consume(handler)) for _ in range(count)]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def until(condition: Any, seconds: float = 30) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.02)


async def test_every_job_arrives_unchanged(broker: Any) -> None:
    async with queue(broker) as q:
        jobs, got = [Job("run.execute", f"r{i}") for i in range(30)], []

        async def handler(job: Job) -> None:
            got.append(job)

        for j in jobs:
            await q.publish(j)
        async with consuming(q, handler):
            await until(lambda: len(got) >= 30)
        assert sorted(got, key=lambda j: j.id) == sorted(jobs, key=lambda j: j.id)
        await q.ping()


async def test_failed_job_is_retried(broker: Any) -> None:
    async with queue(broker) as q:
        tries = []

        async def handler(job: Job) -> None:
            tries.append(job.ref_id)
            if len(tries) < 3:
                raise RuntimeError("not yet")

        await q.publish(Job("k", "r"))
        async with consuming(q, handler):
            await until(lambda: len(tries) == 3)
            await asyncio.sleep(0.6)
        assert tries == ["r"] * 3


async def test_hopeless_job_stops_and_does_not_block_others(broker: Any) -> None:
    async with queue(broker, max_deliveries=2) as q:
        seen = []

        async def handler(job: Job) -> None:
            seen.append(job.ref_id)
            if job.ref_id == "bad":
                raise RuntimeError("never")

        await q.publish(Job("k", "bad"))
        await q.publish(Job("k", "good"))
        async with consuming(q, handler):
            await until(lambda: "good" in seen and seen.count("bad") >= 2)
            await asyncio.sleep(1.5)
        assert (seen.count("bad"), seen.count("good")) == (2, 1)


async def test_consumers_share_the_work(broker: Any) -> None:
    async with queue(broker) as q:
        got = []

        async def handler(job: Job) -> None:
            await asyncio.sleep(0.005)
            got.append(job.id)

        async with consuming(q, handler, count=3):
            for i in range(40):
                await q.publish(Job("k", f"r{i}"))
            await until(lambda: len(set(got)) == 40)
            await asyncio.sleep(0.3)
        assert len(got) == 40


async def test_jobs_wait_for_a_consumer_that_starts_later(broker: Any) -> None:
    if broker[0] == "memory":
        pytest.skip("the in-memory queue lives in one process")
    topic, got = f"t-{new_id()}", []

    async def handler(job: Job) -> None:
        got.append(job.ref_id)

    async with queue(broker, topic) as q:
        await q.publish(Job("k", "r"))
    async with queue(broker, topic) as q, consuming(q, handler):
        await until(lambda: got == ["r"])


async def test_temporal_follows_the_work_itself(broker: Any) -> None:
    if broker[0] != "temporal":
        pytest.skip("other queues are done once a job is claimed")
    from temporalio.client import WorkflowExecutionStatus

    finish = asyncio.Event()

    async def handler(job: Job) -> asyncio.Task[Any]:
        return asyncio.create_task(finish.wait())

    async with queue(broker) as q, consuming(q, handler):
        job = Job("run.execute", "r1")
        await q.publish(job)
        await q.publish(job)
        workflow = q._client.get_workflow_handle(f"{q._s.topic}-{job.id}")
        await asyncio.sleep(1)
        assert (await workflow.describe()).status == WorkflowExecutionStatus.RUNNING
        finish.set()
        await asyncio.wait_for(workflow.result(), 20)
