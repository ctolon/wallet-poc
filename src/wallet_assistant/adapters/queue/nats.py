from __future__ import annotations

import asyncio
import logging

import nats
from nats.errors import TimeoutError as NatsTimeout
from nats.js.api import AckPolicy, ConsumerConfig, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import BadRequestError

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

log = logging.getLogger(__name__)


class NatsQueue:
    """JetStream work queue with a durable pull consumer."""

    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings
        self._stream = settings.topic.upper().replace("-", "_").replace(".", "_")
        self._dead = f"{settings.topic}.dead"

    async def start(self) -> None:
        self._nc = await nats.connect(
            self._s.url.get_secret_value(), max_reconnect_attempts=-1, connect_timeout=5
        )
        self._js = self._nc.jetstream()
        await self._ensure(
            StreamConfig(
                name=self._stream,
                subjects=[f"{self._s.topic}.jobs"],
                retention=RetentionPolicy.WORK_QUEUE,
                storage=StorageType.FILE,
            )
        )
        await self._ensure(
            StreamConfig(
                name=f"{self._stream}_DEAD",
                subjects=[self._dead],
                storage=StorageType.FILE,
                max_age=30 * 86400,
            )
        )

    async def _ensure(self, config: StreamConfig) -> None:
        try:
            await self._js.add_stream(config)
        except BadRequestError:  # exists with other settings, for example replicas set by an operator
            await self._js.stream_info(config.name or "")

    async def publish(self, job: Job) -> None:
        # The message id lets the server drop a duplicate when the outbox publishes twice.
        await self._js.publish(f"{self._s.topic}.jobs", encode(job), headers={"Nats-Msg-Id": job.id})

    async def consume(self, handler: JobHandler) -> None:
        config = ConsumerConfig(
            ack_policy=AckPolicy.EXPLICIT,
            ack_wait=30,
            max_deliver=self._s.max_deliveries + 1,
            max_ack_pending=1000,
        )
        sub = await self._js.pull_subscribe(
            f"{self._s.topic}.jobs", durable=self._s.group, stream=self._stream, config=config
        )
        while True:
            try:
                messages = await sub.fetch(1, timeout=5)
            except (NatsTimeout, TimeoutError):
                continue
            except Exception as e:
                log.warning("cannot read the queue", extra={"reason": str(e)[:200]})
                await asyncio.sleep(1)  # reconnecting
                continue
            for msg in messages:
                try:
                    await handler(decode(msg.data))
                except Exception:
                    delivery = msg.metadata.num_delivered or 1
                    if delivery >= self._s.max_deliveries:
                        await self._js.publish(self._dead, msg.data)
                        await msg.term()
                    else:
                        await msg.nak(delay=min(2**delivery, 30) / 4)
                else:
                    await msg.ack()

    async def ping(self) -> None:
        await self._nc.flush(timeout=3)

    async def close(self) -> None:
        await self._nc.close()
