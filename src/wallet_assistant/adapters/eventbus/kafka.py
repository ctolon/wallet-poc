from __future__ import annotations

import time
from collections.abc import AsyncIterator

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError

from wallet_assistant.adapters.eventbus.tail import TailEventBus


class KafkaEventBus(TailEventBus):
    """A topic with one partition, because its order is what clients rely on."""

    async def _connect(self) -> None:
        server, topic = self._s.url.get_secret_value(), self._s.topic
        admin = AIOKafkaAdminClient(bootstrap_servers=server)
        await admin.start()
        try:
            brokers = len((await admin.describe_cluster())["brokers"])
            keep = {"retention.ms": str(self._s.ttl_seconds * 1000)}
            await admin.create_topics([NewTopic(topic, 1, min(3, brokers), topic_configs=keep)])
        except TopicAlreadyExistsError:
            pass
        finally:
            await admin.close()
        self._producer = AIOKafkaProducer(bootstrap_servers=server, acks="all")
        await self._producer.start()

    async def _send(self, body: bytes) -> None:
        await self._producer.send_and_wait(self._s.topic, body, partition=0)

    async def _follow(self, after: int | None) -> AsyncIterator[tuple[int, bytes]]:
        # Without "earliest" a new topic starts behind the first message, if that arrives while this one is getting ready.
        consumer = AIOKafkaConsumer(
            bootstrap_servers=self._s.url.get_secret_value(),
            enable_auto_commit=False,
            fetch_max_wait_ms=50,
            auto_offset_reset="earliest",
        )
        await consumer.start()
        try:
            partition = TopicPartition(self._s.topic, 0)
            consumer.assign([partition])
            if after is None:
                since = int((time.time() - self._s.ttl_seconds) * 1000)
                found = (await consumer.offsets_for_times({partition: since}))[partition]
                if found:
                    consumer.seek(partition, found.offset)
            else:
                consumer.seek(partition, after + 1)
            async for m in consumer:
                yield m.offset, m.value or b""
        finally:
            await consumer.stop()

    async def ping(self) -> None:
        await self._producer.client.fetch_all_metadata()  # raises when no broker answers

    async def close(self) -> None:
        await super().close()
        await self._producer.stop()
