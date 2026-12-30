from __future__ import annotations

import asyncio
import logging
import os
from contextlib import suppress
from typing import Any

import grpc
from google.api_core.exceptions import AlreadyExists, DeadlineExceeded, GoogleAPICallError
from google.pubsub_v1 import PublisherAsyncClient, SubscriberAsyncClient
from google.pubsub_v1.services.publisher.transports import PublisherGrpcAsyncIOTransport
from google.pubsub_v1.services.subscriber.transports import SubscriberGrpcAsyncIOTransport

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

log = logging.getLogger(__name__)


class PubSubQueue:
    """Google Cloud Pub/Sub. Uses the application default credentials, or the emulator in PUBSUB_EMULATOR_HOST.

    Pub/Sub counts deliveries only together with a dead-letter policy of five or more, so the count travels with the
    message: a failed job is published again and the old message acknowledged.
    """

    ack_seconds = 60

    def __init__(self, settings: QueueSettings) -> None:
        if not settings.project:
            raise RuntimeError("queue.project is required for pubsub")
        self._s, base = settings, f"projects/{settings.project}"
        self._topic, self._dead = f"{base}/topics/{settings.topic}", f"{base}/topics/{settings.topic}-dead"
        self._subscription = f"{base}/subscriptions/{settings.topic}-{settings.group}"
        self._retries: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        if emulator := os.environ.get("PUBSUB_EMULATOR_HOST"):
            to = PublisherGrpcAsyncIOTransport(channel=grpc.aio.insecure_channel(emulator))
            from_ = SubscriberGrpcAsyncIOTransport(channel=grpc.aio.insecure_channel(emulator))
            self._out, self._in = PublisherAsyncClient(transport=to), SubscriberAsyncClient(transport=from_)
        else:
            self._out, self._in = PublisherAsyncClient(), SubscriberAsyncClient()
        for topic in (self._topic, self._dead):
            with suppress(AlreadyExists):
                await self._out.create_topic(name=topic)
        for name, topic in ((self._subscription, self._topic), (f"{self._subscription}-dead", self._dead)):
            # A topic without a subscription forgets its messages, so the dead letters need one as well.
            request: Any = {
                "name": name,
                "topic": topic,
                "ack_deadline_seconds": self.ack_seconds,
                "expiration_policy": {},
            }
            with suppress(AlreadyExists):
                await self._in.create_subscription(request=request)

    async def _send(self, topic: str, data: bytes, delivery: int = 1) -> None:
        message: Any = {"data": data, "attributes": {"delivery": str(delivery)}}
        await self._out.publish(topic=topic, messages=[message])

    async def publish(self, job: Job) -> None:
        await self._send(self._topic, encode(job))

    async def consume(self, handler: JobHandler) -> None:
        while True:
            try:
                reply = await self._in.pull(subscription=self._subscription, max_messages=1, timeout=10)
                for received in reply.received_messages:
                    await self._handle(received, handler)
            except DeadlineExceeded:
                continue
            except GoogleAPICallError as e:
                log.warning("cannot read the queue", extra={"reason": str(e)[:200]})
                await asyncio.sleep(1)

    async def _handle(self, received: Any, handler: JobHandler) -> None:
        data, delivery = received.message.data, int(received.message.attributes.get("delivery", 1))
        try:
            await handler(decode(data))
        except Exception:
            retry = asyncio.create_task(self._again(received.ack_id, data, delivery))
            self._retries.add(retry)
            retry.add_done_callback(self._retries.discard)
        else:
            await self._ack(received.ack_id)

    async def _again(self, ack_id: str, data: bytes, delivery: int) -> None:
        """If the process dies while this waits, the old message comes back by itself."""
        if delivery < self._s.max_deliveries:
            await asyncio.sleep(min(2**delivery, 30) / 4)
            await self._send(self._topic, data, delivery + 1)
        else:
            await self._send(self._dead, data, delivery)
        await self._ack(ack_id)

    async def _ack(self, ack_id: str) -> None:
        await self._in.acknowledge(subscription=self._subscription, ack_ids=[ack_id])

    async def ping(self) -> None:
        await self._in.get_subscription(subscription=self._subscription, timeout=5)

    async def close(self) -> None:
        for retry in list(self._retries):
            retry.cancel()
        await asyncio.gather(*self._retries, return_exceptions=True)
        await self._out.transport.close()
        await self._in.transport.close()
