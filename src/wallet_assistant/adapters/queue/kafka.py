from __future__ import annotations

import asyncio
import contextlib

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings


class KafkaQueue:
    """Offsets are committed after each job. Kafka cannot redeliver one record, so retries happen in place."""

    partitions = 12

    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings
        self._servers = settings.url.get_secret_value().removeprefix("kafka://")
        self._dead = f"{settings.topic}.dead"

    async def start(self) -> None:
        admin = AIOKafkaAdminClient(bootstrap_servers=self._servers)
        await admin.start()
        try:
            # Three copies where the cluster has three brokers, otherwise as many as it has.
            replicas = min(len((await admin.describe_cluster())["brokers"]), 3)
            for name, partitions in ((self._s.topic, self.partitions), (self._dead, 1)):
                with contextlib.suppress(TopicAlreadyExistsError):
                    await admin.create_topics([NewTopic(name, partitions, replicas)])
        finally:
            await admin.close()
        self._producer = AIOKafkaProducer(
            bootstrap_servers=self._servers, acks="all", enable_idempotence=True
        )
        await self._producer.start()

    async def publish(self, job: Job) -> None:
        await self._producer.send_and_wait(self._s.topic, encode(job), key=job.ref_id.encode())

    async def consume(self, handler: JobHandler) -> None:
        consumer = AIOKafkaConsumer(
            self._s.topic,
            bootstrap_servers=self._servers,
            group_id=self._s.group,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )
        await consumer.start()
        try:
            async for record in consumer:
                await self._handle(record.value or b"", handler)
                await consumer.commit()
        finally:
            await consumer.stop()

    async def _handle(self, value: bytes, handler: JobHandler) -> None:
        for delivery in range(1, self._s.max_deliveries + 1):
            try:
                await handler(decode(value))
                return
            except Exception:
                if delivery < self._s.max_deliveries:
                    await asyncio.sleep(min(2**delivery, 30) / 10)
        await self._producer.send_and_wait(self._dead, value)

    async def ping(self) -> None:
        await self._producer.client.fetch_all_metadata()

    async def close(self) -> None:
        await self._producer.stop()
