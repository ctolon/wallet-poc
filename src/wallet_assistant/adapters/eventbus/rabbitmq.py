from __future__ import annotations

from collections.abc import AsyncIterator

import aio_pika

from wallet_assistant.adapters.eventbus.tail import TailEventBus


class RabbitEventBus(TailEventBus):
    """A queue of type `stream`, which keeps its messages after they were read."""

    async def _connect(self) -> None:
        self._conn = await aio_pika.connect_robust(self._s.url.get_secret_value())
        self._out = await self._conn.channel()
        await self._declare(self._out)

    async def _declare(self, channel: aio_pika.abc.AbstractChannel) -> aio_pika.abc.AbstractQueue:
        # RabbitMQ deletes whole segments, so small ones keep the disk small.
        keep = {
            "x-queue-type": "stream",
            "x-max-age": f"{self._s.ttl_seconds}s",
            "x-stream-max-segment-size-bytes": 20_000_000,
        }
        return await channel.declare_queue(self._s.topic, durable=True, arguments=keep)

    async def _send(self, body: bytes) -> None:
        await self._out.default_exchange.publish(aio_pika.Message(body), routing_key=self._s.topic)

    async def _follow(self, after: int | None) -> AsyncIterator[tuple[int, bytes]]:
        connection = await aio_pika.connect(self._s.url.get_secret_value())
        async with connection:
            channel = await connection.channel()
            await channel.set_qos(500)
            queue = await self._declare(channel)
            start = f"{self._s.ttl_seconds}s" if after is None else after + 1
            async with queue.iterator(arguments={"x-stream-offset": start}) as messages:
                async for m in messages:
                    offset = m.headers["x-stream-offset"]
                    if after is None or int(str(offset)) > after:  # it starts at the beginning of a chunk
                        yield int(str(offset)), m.body
                    await m.ack()

    async def ping(self) -> None:
        if self._conn.is_closed or not self._conn.connected.is_set():
            raise ConnectionError("not connected to RabbitMQ")

    async def close(self) -> None:
        await super().close()
        await self._conn.close()
