from __future__ import annotations

import asyncio
import logging

from azure.servicebus import ServiceBusMessage
from azure.servicebus.aio import ServiceBusClient
from azure.servicebus.exceptions import ServiceBusError

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

log = logging.getLogger(__name__)


class ServiceBusQueue:
    """Azure Service Bus queue named `queue.topic`; `queue.url` is the connection string.

    The queue has to exist, so the connection string needs only Send and Listen. Give it a maximum delivery count above
    `queue.max_deliveries`; with duplicate detection it drops what the outbox sends twice.
    """

    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings

    async def start(self) -> None:
        self._client = ServiceBusClient.from_connection_string(self._s.url.get_secret_value())
        self._sender = self._client.get_queue_sender(self._s.topic)
        self._sending = asyncio.Lock()  # one sender may not be used by two tasks at once
        await self.ping()

    async def publish(self, job: Job) -> None:
        async with self._sending:
            await self._sender.send_messages(ServiceBusMessage(encode(job), message_id=job.id))

    async def consume(self, handler: JobHandler) -> None:
        while True:
            try:
                async with self._client.get_queue_receiver(self._s.topic) as receiver:
                    while True:
                        for message in await receiver.receive_messages(max_message_count=1, max_wait_time=5):
                            try:
                                await handler(decode(b"".join(message.body)))
                            except Exception as e:
                                if (message.delivery_count or 0) + 1 >= self._s.max_deliveries:
                                    await receiver.dead_letter_message(message, reason=type(e).__name__)
                                else:
                                    await receiver.abandon_message(message)
                            else:
                                await receiver.complete_message(message)
            except ServiceBusError as e:
                log.warning("cannot read the queue", extra={"reason": str(e)[:200]})
                await asyncio.sleep(1)

    async def ping(self) -> None:
        async with self._client.get_queue_receiver(self._s.topic) as receiver:
            await receiver.peek_messages(max_message_count=1, timeout=5)

    async def close(self) -> None:
        await self._sender.close()
        await self._client.close()
