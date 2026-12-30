from __future__ import annotations

import asyncio

import aio_pika
from aio_pika.abc import AbstractIncomingMessage

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings


class RabbitQueue:
    """Quorum queue.

    A failed job goes to the back of the queue with its own attempt count: the broker neither counts
    explicit rejections nor moves them behind other messages. Its delivery limit still stops a job that
    keeps killing its worker.
    """

    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings
        self._dead = f"{settings.topic}.dead"

    async def start(self) -> None:
        self._conn = await aio_pika.connect_robust(self._s.url.get_secret_value())
        self._channel = await self._conn.channel(publisher_confirms=True)
        await self._channel.declare_queue(self._dead, durable=True, arguments={"x-queue-type": "quorum"})
        await self._declare(self._channel)

    async def _declare(self, channel: aio_pika.abc.AbstractChannel) -> aio_pika.abc.AbstractQueue:
        arguments = {
            "x-queue-type": "quorum",
            "x-delivery-limit": 20,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": self._dead,
        }
        return await channel.declare_queue(self._s.topic, durable=True, arguments=arguments)

    async def publish(self, job: Job) -> None:
        await self._send(self._s.topic, encode(job), 1)

    async def _send(self, queue: str, body: bytes, attempt: int) -> None:
        message = aio_pika.Message(
            body, headers={"x-attempt": attempt}, delivery_mode=aio_pika.DeliveryMode.PERSISTENT
        )
        await self._channel.default_exchange.publish(message, routing_key=queue)

    async def consume(self, handler: JobHandler) -> None:
        async with await self._conn.channel() as channel:
            await channel.set_qos(prefetch_count=1)
            queue = await self._declare(channel)

            async def on_message(message: AbstractIncomingMessage) -> None:
                try:
                    await handler(decode(message.body))
                except Exception:
                    attempt = int(str(message.headers.get("x-attempt", 1)))
                    await asyncio.sleep(min(2**attempt, 30) / 10)
                    dead = attempt >= self._s.max_deliveries
                    await self._send(self._dead if dead else self._s.topic, message.body, attempt + 1)
                await (
                    message.ack()
                )  # after the copy is stored, so a crash repeats the job rather than losing it

            await queue.consume(on_message)
            await asyncio.Future()

    async def ping(self) -> None:
        if self._conn.is_closed or not self._conn.connected.is_set():
            raise ConnectionError("rabbitmq is not connected")

    async def close(self) -> None:
        await self._conn.close()
